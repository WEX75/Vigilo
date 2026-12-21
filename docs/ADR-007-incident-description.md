# ADR 007: Descrierea opțională a incidentului cu un model vizual local

**Data:** 21 Decembrie 2026
**Status:** Propus (opțional, oprit implicit; recomandat să rămână oprit, vezi Consecințe)

## Context
Alerta spune ce regulă s-a declanșat („staționare prelungită”, „grup de persoane”) și trimite poza. Noaptea, pe telefon, poza e mică și întunecată, iar proprietarul trebuie să decidă repede dacă sună la 112. O propoziție de tipul „Două persoane stau lângă ușă și una se apleacă spre încuietoare” ar ajuta. Modelele vizual-lingvistice (VLM) pot scrie asemenea propoziții, dar sunt mari și lente pe procesor, iar trimiterea pozelor într-un serviciu din cloud contrazice ADR-004 (imaginile rămân în magazin).

## Decizie
1. **Opțional, oprit implicit:** `VIGILO_DESCRIBE=1` îl pornește. Fără el nu se încarcă și nu rulează nimic.
2. **Model local, prin Ollama** (un server de modele care rulează pe același calculator, apelat prin HTTP cu `httpx`, deja folosit pentru Telegram; nicio dependență Python nouă). Model implicit `gemma3:4b` (multilingv, scrie în română), schimbabil cu `VIGILO_DESCRIBE_MODEL`. Poza nu părăsește calculatorul.
3. **Doar poza incidentului, o singură dată, după alertă:** un fir separat primește evenimentul `incident_opened` (Observer pe `EventBus`), trimite poza la model, salvează propoziția în coloana nouă `incidents.description` și publică `incident_updated`, ca dashboard-ul să o afișeze. Nu întârzie niciodată pipeline-ul sau mesajul Telegram.
4. **Acțiuni, niciodată identitate:** promptul cere doar ce fac persoanele și câte sunt, fără fețe, vârstă, sex, păr sau haine. `clean_description()` păstrează prima propoziție și **aruncă** orice răspuns care tot menționează astfel de trăsături, în loc să încerce să-l repare. Textul aruncat nu este scris în log.
5. **Erori:** dacă Ollama nu rulează sau modelul lipsește, eroarea apare o singură dată în log și incidentul rămâne fără descriere; alertele merg normal.

## Alternative analizate
- **Serviciu din cloud (de exemplu un API de VLM):** respinsă: pozele cu oameni ar ieși din magazin (ADR-004, GDPR).
- **Model rulat direct în backend cu `transformers`/`torch`:** respinsă pentru acum: dependențe mari, memorie în plus în procesul care face detecția, iar un model blocat ar putea opri pipeline-ul. Ollama rulează separat și se poate opri sau schimba fără să atingem backend-ul.
- **Modele mai mici (moondream):** mai rapide, dar scriu doar în engleză.
- **Descriere la fiecare cadru:** respinsă: secunde per imagine, iar o propoziție per incident e suficientă.

## Consecințe
- **Măsurat (21 Decembrie 2026, laptop AMD Ryzen 7 260, `backend/scripts/bench_describe.py`, 4 poze de incident pe care modelul nu le mai văzuse):** 69 de secunde pe poză (între 68,5 și 69,5), la fel cu sau fără placa grafică permisă (Ollama a folosit procesorul). O întrebare repetată despre aceeași poză răspunde în circa o secundă, din cache-ul Ollama; aceea nu este viteza reală.
- **Calitate:** pe strada goală modelul a „văzut” trei persoane; la poza cu patru persoane a numărat două; o dată a scris „treizeci și două”. Niciun răspuns nu a menționat sex, vârstă sau haine, deci filtrul nu a avut ce arunca.
- **Recomandare:** rămâne oprit. Cu 69 de secunde pe un laptop (mai mult pe un N100) și cu numărători greșite, propoziția ar putea induce în eroare. Codul rămâne, cu teste, pentru un model mai bun.
- **Pozitive:** context în plus pentru proprietar, fără date care să plece din magazin; complet opțional.
- **Negative / Limitări:** un program în plus de instalat (Ollama) și câțiva GB de model; pe un N100 durează mai mult; un model de limbaj poate greși sau inventa, deci propoziția e doar un ajutor, decizia rămâne a omului pe baza pozei. Descrierea nu ajunge încă în Telegram, doar în dashboard.
