# ADR 004: Instalarea Vigilo pe un calculator mereu pornit din magazin

**Data:** 07 Decembrie 2026
**Status:** Acceptat

## Context
Vigilo trebuie să urmărească toată noaptea camerele pe care magazinul le are deja (ADR-003), când nu este nimeni acolo. Camerele IP și DVR-urile dau fluxul RTSP doar în rețeaua locală, iar detecția consumă procesor continuu. Până acum aplicația a rulat pe laptopul echipei, care se închide, intră în repaus și pleacă acasă cu proprietarul. Aveam de ales unde rulează procesarea într-o instalare reală și cine o instalează.

## Decizie
1. **Un calculator mereu pornit, în magazin:** Vigilo rulează fără monitor (headless) pe un mini PC x86 mic, de exemplu cu procesor Intel N100, sau pe PC-ul pe care magazinul îl are deja. Este conectat la camere prin rețeaua locală.
2. **Pornire automată cu Docker:** Serviciile pornesc cu `docker compose` și au `restart: unless-stopped`, deci revin singure după o eroare sau după repornirea calculatorului. Baza de date și pozele stau în volumul `/data`.
3. **Laptopul doar pentru configurare și demo:** Din dashboard se desenează zonele și se creează regulile. După aceea alertele ajung pe Telegram și nu mai este nevoie de un browser deschis. Sunetul din browser este doar o sirenă locală, pentru cine are pagina deschisă.
4. **Model de business:** Vigilo este vândut și montat de instalatorii de camere (CCTV), ca echipament plus abonament lunar. Ei ajung deja în magazine și cunosc camerele și rețeaua clientului.

## Alternative analizate
- **Software direct pe cameră:** Respinsă deoarece firmware-ul camerelor obișnuite este închis. Există doar platforme ale unor producători, precum Axis ACAP, care ne-ar lega de o singură marcă și ar exclude camerele existente.
- **Procesare în cloud:** Respinsă deoarece cere upload video 24/7, scoate din magazin imagini cu angajați și trecători, iar camerele nu sunt accesibile din internet fără deschiderea rețelei magazinului.
- **Raspberry Pi:** Respinsă deoarece detecția este mai lentă decât pe un mini PC x86.

## Consecințe
- **Pozitive:** Funcționează cu camerele existente, imaginile rămân în magazin (pleacă doar poza incidentului, pe Telegram), iar proprietarul are nevoie doar de telefon.
- **Pene de curent și de rețea:** Regula `camera_offline` acoperă întreruperile care opresc camera sau legătura cu ea. Este nevoie de un UPS pentru calculator și pentru router. Dacă se opresc chiar calculatorul sau internetul magazinului, alerta nu mai poate pleca, iar un mesaj Telegram eșuat nu este retrimis.
- **Negative / Limitări:** Magazinul are un echipament în plus de întreținut. Performanța pe un N100 nu este măsurată încă și trebuie verificată înainte de prima instalare. Pe un PC existent trebuie oprit modul de repaus, iar Docker trebuie să pornească odată cu sistemul.
- **De făcut ulterior:** O cale de configurare de la distanță pentru instalatori. Porturile sunt deschise doar pe `127.0.0.1`, fiindcă API-ul nu are autentificare, deci acum configurarea se face pe acel calculator sau printr-un tunel SSH.
