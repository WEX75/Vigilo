"""Optional one-sentence description of an incident photo by a local vision-language model.

With VIGILO_DESCRIBE=1, every new incident's snapshot is sent to a model running on the
same computer (Ollama, by default gemma3:4b) and the answer is stored with the incident
and pushed to the dashboard. It runs in its own thread after the alert has gone out:
it never delays the pipeline or the Telegram message.

The sentence is about what people do, never who they are. The prompt asks for that and
clean_description() drops any answer that still mentions gender, age, faces, hair or
clothes, instead of trying to repair it.
"""

from __future__ import annotations

import base64
import logging
import os
import queue
import re
import threading
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from .database import IncidentRepository
from .events import EventBus, Unsubscribe
from .incidents import INCIDENTS_TOPIC
from .schemas import Incident
from .snapshots import SnapshotStore

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemma3:4b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
MAX_DESCRIPTION_CHARS = 220

PROMPT_RO = (
    "Imaginea vine de la camera de supraveghere a unui magazin închis, noaptea. "
    "Scrie o singură propoziție scurtă, în limba română, despre ce fac persoanele din imagine "
    "și câte sunt (de exemplu: stau lângă ușă, se uită pe geam, se apleacă spre încuietoare, "
    "cară ceva, trec pe lângă). Folosește doar cuvântul „persoană” sau „persoane”. "
    "Nu descrie fețe, vârstă, sex, păr, haine, culori de haine sau alte trăsături care ar putea "
    "identifica pe cineva. Dacă nu se vede nicio persoană, scrie: Nu se vede nicio persoană."
)

# Words that describe who someone is or what they look like, not what they do.
_IDENTITY_WORDS = re.compile(
    r"\b("
    r"bărbat\w*|barbat\w*|femei\w*|femeie|doamn\w*|domn\w*|băiat\w*|baiat\w*|fat[ăa]|fete|"
    r"tân[ăa]r\w*|tanar\w*|bătrân\w*|batran\w*|vârstnic\w*|varstnic\w*|copil\w*|adolescent\w*|"
    # Not "față" (în fața ușii = in front of the door), "poartă" (gate) or "păr..." (părăsește).
    r"fețe|chip\w*|păr|părul|barb[ăa]\w*|mustaț\w*|chel\w*|blond\w*|brunet\w*|ochelari|"
    r"geac[ăa]\w*|hanorac\w*|glug[ăa]\w*|șapc[ăa]\w*|sapc[ăa]\w*|tricou\w*|cămaș[ăa]\w*|"
    r"pantalon\w*|blugi|rochi\w*|costum\w*|haine|îmbrăcat\w*|imbracat\w*|purt[âa]nd|"
    r"ani\b|vârst[ăa]\w*|varst[ăa]\w*|rrom\w*|țigan\w*|asiatic\w*|african\w*|"
    r"man|woman|men|women|boy|girl|male|female|beard|hair|jacket|hoodie"
    r")\b",
    re.IGNORECASE,
)


def clean_description(text: str) -> str | None:
    """First sentence, trimmed; None if empty or if it mentions personal traits."""
    text = re.sub(r"[*_`#>\"“”]", "", text).strip()
    if not text:
        return None
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].strip()
    if len(sentence) > MAX_DESCRIPTION_CHARS:
        sentence = sentence[: MAX_DESCRIPTION_CHARS - 3].rsplit(" ", 1)[0] + "..."
    if _IDENTITY_WORDS.search(sentence):
        return None
    if sentence[-1] not in ".!?":
        sentence += "."
    return sentence[0].upper() + sentence[1:]


class Describer(Protocol):
    name: str

    def describe(self, jpeg: bytes) -> str: ...


class FakeDescriber:
    """Fixed answers, for tests without a model."""

    name = "fake"

    def __init__(self, answer: str | Callable[[bytes], str] = "O persoană stă lângă ușă.") -> None:
        self._answer = answer
        self.images: list[bytes] = []

    def describe(self, jpeg: bytes) -> str:
        self.images.append(jpeg)
        return self._answer(jpeg) if callable(self._answer) else self._answer


class OllamaDescriber:
    """A vision model served by a local Ollama (http://127.0.0.1:11434): the photo never leaves the box."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_OLLAMA_URL,
        *,
        client: httpx.Client | None = None,
        timeout: float = 180.0,
        cpu_only: bool = False,
    ) -> None:
        self.name = f"ollama:{model}"
        self._model = model
        self._url = base_url.rstrip("/") + "/api/generate"
        self._client = client or httpx.Client(timeout=timeout)
        self._cpu_only = cpu_only

    def describe(self, jpeg: bytes) -> str:
        options: dict[str, Any] = {"temperature": 0, "num_predict": 80}
        if self._cpu_only:
            options["num_gpu"] = 0
        resp = self._client.post(
            self._url,
            json={
                "model": self._model,
                "prompt": PROMPT_RO,
                "images": [base64.b64encode(jpeg).decode("ascii")],
                "stream": False,
                "options": options,
            },
        )
        resp.raise_for_status()
        return str(resp.json().get("response", ""))


def create_describer_from_env() -> Describer | None:
    """VIGILO_DESCRIBE=1 turns it on; VIGILO_DESCRIBE_MODEL and VIGILO_OLLAMA_URL pick the model."""
    if os.environ.get("VIGILO_DESCRIBE", "").strip().lower() not in ("1", "true", "yes", "on"):
        logger.info("incident descriptions: off")
        return None
    model = os.environ.get("VIGILO_DESCRIBE_MODEL", "").strip() or DEFAULT_MODEL
    url = os.environ.get("VIGILO_OLLAMA_URL", "").strip() or DEFAULT_OLLAMA_URL
    logger.info("incident descriptions: %s through Ollama", model)
    return OllamaDescriber(model, url)


def attach_incident_describer(
    bus: EventBus,
    describer: Describer,
    repo: IncidentRepository,
    snapshots: SnapshotStore,
    *,
    async_delivery: bool = True,
) -> Unsubscribe:
    """Describe the snapshot of every opened incident, store it and publish the update (Observer)."""
    work: queue.Queue[Incident | None] = queue.Queue()
    last_error: list[str] = []

    def describe(incident: Incident) -> None:
        path = repo.get_snapshot_path(incident.id)
        jpeg = snapshots.read(path) if path else None
        if not jpeg:
            return
        try:
            answer = describer.describe(jpeg)
        except httpx.HTTPError as exc:
            reason = f"{type(exc).__name__}"
            if last_error != [reason]:  # an absent model server is logged once, not per incident
                logger.error("incident description failed (%s): is Ollama running with the model?", reason)
            last_error[:] = [reason]
            return
        last_error.clear()
        description = clean_description(answer)
        if description is None:
            # The answer is not logged: it may describe a person.
            logger.warning("incident %s: description dropped (empty, or about personal traits)", incident.id)
            return
        updated = repo.set_description(incident.id, description)
        if updated is not None:
            bus.publish(INCIDENTS_TOPIC, {"type": "incident_updated", "incident": updated})

    def worker() -> None:
        while (incident := work.get()) is not None:
            try:
                describe(incident)
            except Exception:
                logger.exception("incident description worker failed")

    thread: threading.Thread | None = None
    if async_delivery:
        thread = threading.Thread(target=worker, name="incident-describer", daemon=True)
        thread.start()

    def on_event(message: Any) -> None:
        if not isinstance(message, dict) or message.get("type") != "incident_opened":
            return
        incident = message.get("incident")
        if isinstance(incident, Incident):
            if async_delivery:
                work.put(incident)
            else:
                describe(incident)

    unsubscribe = bus.subscribe(INCIDENTS_TOPIC, on_event)

    def stop() -> None:
        unsubscribe()
        if thread is not None:
            work.put(None)
            thread.join(timeout=2.0)

    return stop
