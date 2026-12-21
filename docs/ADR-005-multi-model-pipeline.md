# ADR 005: Al doilea model (pose) doar pentru oamenii din zonele interzise

**Data:** 21 Decembrie 2026
**Status:** Propus (de discutat în echipă)

## Context
Regulile de până acum (ADR-003) se uită doar la unde stă o persoană și cât timp: staționare, grup, intrări repetate, intruziune. Unele comportamente suspecte la ușă nu se văd din cutia persoanei: cineva ghemuit la încuietoare, cineva care întinde mâinile spre cameră sau spre marginea rulourilor, o persoană căzută care nu se mai mișcă. Pentru ele avem nevoie de poziția corpului (17 puncte cheie: umeri, coate, încheieturi, șolduri, genunchi, glezne).

Un model de pose (yolo11n-pose) costă cam cât detectorul de persoane. Rulat pe tot cadrul, la fiecare cadru, ar înjumătăți viteza pe un mini PC (ADR-004), deși în cele mai multe nopți nu e nimeni la ușă. Motorul de reguli trebuie să rămână fără Ultralytics și OpenCV (testat fără model).

## Decizie
1. **Interfață `Analyzer` (Strategy)** în `backend/app/analyzers.py`: primește cadrul și câteva persoane urmărite și întoarce punctele cheie pentru fiecare. Implementări: `PoseAnalyzer` (yolo11n-pose, importat leneș), `NullAnalyzer` (`VIGILO_POSE=0`), `FakeAnalyzer` (teste).
2. **Rulează doar unde contează:** `SecurityEngine.pose_candidates` alege persoanele care sunt, cât timp sistemul e armat, într-o zonă interzisă care are o regulă de postură. Restul nu ajung niciodată la al doilea model. Pe o noapte liniștită costul e zero.
3. **Pe decupaje, nu pe tot cadrul:** fiecare persoană aleasă e decupată (cu 10% margine) și trimisă la 256 px; din decupaj se ia persoana cea mai mare. Punctele sunt duse înapoi în coordonatele cadrului 640x480.
4. **Geometrie simplă și pură** în `backend/app/postures.py`: `crouching` (șoldurile aproape de glezne sau genunchi față de lungimea trunchiului), `hands_high` (o încheietură clar deasupra umerilor), `lying_still` (trunchi la mai puțin de 30 de grade de orizontală, sau o cutie de cel puțin 2 ori mai lată decât înaltă, și persoana nu se mută). Punctele cu încredere sub 0,5 sunt ignorate; fără picioare vizibile nu se decide „ghemuit”.
5. **Gravitate mereu scăzută, fără sirenă:** cele trei reguli noi sunt `low`. Schema refuză `high` pentru ele. Ele completează incidentul zonei (agregare, ADR-003), nu sună singure în browser.
6. **Modelul se încarcă la prima nevoie.** Dacă nu se poate încărca (lipsește fișierul, nu e internet), se scrie o dată în log, regulile de postură tac, iar restul aplicației merge.
7. Punctele cheie trăiesc doar în memorie, pentru cadrul curent (și desenate pe imaginea MJPEG); nu se salvează. Nu identifică pe nimeni: sunt poziții de încheieturi, nu fețe.

## Alternative analizate
- **Pose pe tot cadrul, la fiecare cadru, în locul detectorului:** respinsă. Un singur model ar face ambele lucruri, dar yolo11n-pose e mai slab decât yolo11n la găsirea oamenilor mici și ar costa la fiecare cadru, chiar fără nimeni la ușă.
- **Clasificator de acțiuni pe secvențe video (de exemplu modele pe clipuri de 16 cadre):** respinsă pentru acum: mult mai lent pe CPU, are nevoie de date de antrenare pe care nu le avem, iar regulile nu mai pot fi explicate.
- **Model de limbaj vizual pe fiecare cadru:** respinsă: secunde per imagine pe CPU.
- **Reguli pe cutie (raportul lățime/înălțime) fără pose:** păstrată doar ca rezervă pentru `lying_still`; pentru ghemuit și mâini ridicate cutia nu spune destul.

## Consecințe
- **Măsurat (21 Decembrie 2026, laptop AMD Ryzen 7 260, doar CPU, `backend/scripts/bench_pose.py`, clipuri sintetice 640x480, toată imaginea zonă interzisă):** fără pose 31,6 - 43,3 fps; cu 2-3 persoane trimise la pose 19,1 - 25,3 fps; `pose_ms` 14,6 - 21,5 ms, adică aproximativ 7 ms pe persoană; pe scena goală nicio diferență (43 fps în ambele cazuri). Pe oamenii în picioare din clipurile sintetice nu a apărut nicio alertă de postură.
- **Verificare cu modelul real:** o persoană rotită la 75 de grade a fost recunoscută ca întinsă (unghi trunchi 17 grade). Rotită la 90 de grade, detectorul de persoane nu a mai văzut-o deloc, deci `lying_still` nu poate porni. O persoană căzută de-a binelea poate fi ratată de primul model, nu de al doilea.
- **Pozitive:** reguli noi cu cost mic și explicabile; motorul rămâne testat cu puncte scrise de mână (`tests/test_pose.py`); detectorul și analizorul se pot schimba independent.
- **Negative / Limitări:** pragurile sunt alese din geometrie, nu măsurate pe filmări reale; trebuie verificate pe clipurile din `eval/` (scenele „ghemuit la ușă” și „întinde mâna spre cameră”). Camera văzută de sus deformează proporțiile corpului. Cu 4-5 oameni la ușă, viteza pe un N100 poate scădea sub ce cere camera; nemăsurat. Încă un fișier de model (6 MB) de descărcat la instalare.
- **De făcut ulterior:** praguri pe filmări reale, măsurare pe N100, eventual pose doar la fiecare al doilea cadru dacă viteza nu ajunge.
