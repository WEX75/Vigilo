# ADR 006: Proxy RTSP local pentru camerele care nu răspund la OPTIONS

**Data:** 21 Decembrie 2026
**Status:** Propus (de verificat pe camera HomeGuard)

## Context
Camera echipei, HomeGuard HGWOB-256, are RTSP pe portul 554 (`/live/ch0`, `/live/ch1` răspund 401, deci cer parolă), dar nu răspunde niciodată la `OPTIONS`. FFmpeg, folosit de OpenCV în `RtspSource`, trimite întotdeauna `OPTIONS` întâi și așteaptă răspunsul, deci conexiunea se blochează înainte de `DESCRIBE`. Nu putem schimba firmware-ul camerei și nici felul în care OpenCV pornește o sesiune RTSP.

## Decizie
1. **Un proxy RTSP mic, în backend** (`backend/app/rtsp_proxy.py`, asyncio, doar biblioteca standard). Ascultă pe `127.0.0.1`, pe un port ales de sistem, câte unul pentru fiecare sursă RTSP.
2. **Răspunde singur la `OPTIONS`** (200 OK, același `CSeq`, lista de metode în `Public`). Orice alt octet (cereri, răspunsuri, pachetele video intercalate) trece neschimbat în ambele sensuri.
3. **Citește mesaje întregi**, nu bucăți: o cerere sau un răspuns RTSP (antet plus `Content-Length`) sau un pachet intercalat (`$`, canal, lungime). Așa un răspuns la `OPTIONS` trimis în timpul transmisiei nu poate cădea în mijlocul unui pachet video.
4. **Camera e contactată doar la prima cerere reală** (`DESCRIBE`). Dacă nu răspunde în 5 secunde, clientul primește `503` imediat în loc să aștepte.
5. **Opțional, `VIGILO_RTSP_PROXY=1`.** `RtspSource` pornește proxy-ul, dă lui OpenCV aceeași adresă cu gazda înlocuită (`127.0.0.1:port`, cu utilizatorul, parola, calea și parametrii păstrați) și cere transport TCP (`rtsp_transport;tcp`), ca video să treacă prin aceeași conexiune. API-ul și logurile arată în continuare adresa camerei, mascată.

## Alternative analizate
- **Alt client RTSP (de exemplu GStreamer sau o bibliotecă Python RTSP):** respinsă: o dependență mare, iar decodarea H.264/H.265 tot prin FFmpeg ar trece.
- **Modificarea opțiunilor FFmpeg:** nu există o opțiune care să sară peste `OPTIONS`.
- **Un server RTSP separat (de exemplu MediaMTX) care preia camera și o republică:** funcționează probabil, dar e încă un program de instalat și configurat la fiecare magazin; rămâne rezervă dacă proxy-ul nu ajunge.
- **Altă cameră:** de evitat, produsul trebuie să meargă cu camerele pe care magazinul le are deja.

## Consecințe
- **Verificat:** testele (`backend/tests/test_rtsp_proxy.py`) folosesc o cameră falsă care, la fel ca HomeGuard, ignoră `OPTIONS`: răspunsul local, trecerea neschimbată a cererilor și răspunsurilor, 60 de pachete video întregi și în ordine cu `OPTIONS` trimise în timpul transmisiei, `503` când camera lipsește, închiderea conexiunii când camera închide. Cu FFmpeg-ul real (`ffprobe`): fără proxy se oprește la `OPTIONS`, prin proxy trece la `DESCRIBE`, `SETUP` și `PLAY`.
- **Neverificat:** camera reală. Pe 21 Decembrie 2026 adresa 172.20.10.9:554 nu a acceptat conexiunea în 3 secunde (laptopul nu era în rețeaua camerei), deci nu s-a trimis nicio cerere. Parola camerei nu a fost folosită.
- **Pozitive:** fără dependențe noi, oprit implicit, nu schimbă nimic pentru celelalte camere.
- **Negative / Limitări:** dacă după `PLAY` camera trimite video doar pe UDP și ignoră cererea de TCP, video nu trece prin proxy; atunci trebuie încercat fără `rtsp_transport;tcp`. Un fir de execuție în plus pentru fiecare sursă RTSP.
