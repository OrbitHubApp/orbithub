# Changelog

## 4.3.2 „Pluto“ – 29.12.2026

Der Satelliten-Betrieb liest jetzt APRS mit, führt dein Empfangslogbuch und nimmt den Ton auf.

### Satelliten-Betrieb
- **APRS-Dekoder** (1200 Baud AFSK, zum Beispiel 145,825 MHz) mit Absender, Digipeater-Weg und Inhalt im Klartext, bei Positionen mit Entfernung und Richtung. Pakete an das eigene Rufzeichen sind rot. Liest auch Aufnahmen. Bisher nur mit künstlichen Signalen geprüft.
- **Mein Logbuch**: „Ins Logbuch“ trägt den laufenden oder zuletzt gehörten Satelliten mit Frequenz, Betriebsart, UTC-Zeit und Höhe ein. Einträge lassen sich mit einer Notiz versehen und löschen.
- **Tonaufnahme** als MP3 in den Download-Ordner, benannt nach Satellit, Datum und Uhrzeit. Bei einem Satellitenwechsel beginnt eine neue Datei, nach dem Überflug endet die Aufnahme von selbst.
- Die Liste „Jetzt und demnächst hörbar“ ist aufgebaut wie auf der Übersicht: mit „Zuletzt gehört“, Meldung an AMSAT und Frequenzen. Kommende Satelliten lassen sich antippen, ohne das Funkgerät umzustellen.

### Übersicht
- Ein Kopfhörer hinter dem Namen zeigt, welche Satelliten in den letzten drei Tagen im eigenen Logbuch stehen, ebenso im Satelliten-Betrieb.

## 4.3.1 „Pluto“ – 29.12.2026

Die Funkseiten sind jetzt so übersichtlich wie die Übersicht, Umschalten geht sofort, und neue Satelliten werden wieder gefunden.

### Satelliten-Betrieb
- Neu aufgebaut: Countdown, Liste „Jetzt und demnächst hörbar“, Betriebsarten, Himmel und Funkgerät in hellen, klar getrennten Boxen. Automatik direkt auf der Seite.
- Bei mehreren gleichzeitig hörbaren Satelliten stellt ein Klick das Funkgerät sofort um, ebenso der Wechsel der Betriebsart. Das gilt auch für Globus und Liste der *Übersicht*.
- Die Liste zeigt dieselben Satelliten wie die Übersicht (24 Stunden statt 120 Minuten).
- **CW-Dekoder** für Baken neben SSTV, auch für Aufnahmen. Sucht Ton und Tempo selbst. Bisher nur mit künstlichen Signalen geprüft.

### Relaisbetrieb und Digitale Betriebsarten
- Gleiche Gestaltung wie die Übersicht. Beim Relaisbetrieb zeigt Rot ein empfangenes Signal, bei FT8/FT4/WSPR eine laufende Aussendung.
- Großer Countdown bis zur nächsten Auswertung, Knopf „Senden abbrechen“ während der Aussendung.

### Neue Satelliten
- Fehler behoben: Satelliten mit sechsstelliger NORAD-Nummer (ab 100000, in TLE-Daten „A1102“) wurden Namen und Frequenzen von SatNOGS nicht zugeordnet. Sie fehlten deshalb auch auf dem Globus und in der Automatik, zum Beispiel SO-131 und AO-129.
- Die Seite zeigt Starts der letzten 90 Tage mit Datum und Frequenz, filterbar nach dem gewählten Funkgerät.

### Außerdem
- Polarplot mit aktueller Satellitenposition am Globus.
- Der Globus zeigt alle gemeldeten Satelliten, auch wenn der IC-7300 gewählt ist.
- Bahndaten lassen sich auf der Seite *Satelliten* wieder von Hand aktualisieren.

## 4.3.0 „Pluto“ – 28.12.2026

OrbitHub bekommt ein neues Gesicht: ein lebendiger Globus zeigt, welche Satelliten du gerade hören kannst, und das Funkgerät folgt ihnen von selbst.

### Neu: Live-Globus
- Drehbare Erdkugel auf *Übersicht* und *Überflüge*: aktive Amateurfunk-Satelliten, Bahn, Empfangsbereich, Nachtseite und eigener Standort in Echtzeit.
- Countdown bis zum nächsten hörbaren Satelliten, Liste „Jetzt und demnächst hörbar“ und der zuletzt gehörte Satellit.
- **Bei AMSAT melden**: füllt das Formular von status.amsat.org vor. Gesendet wird erst nach deiner Bestätigung auf der AMSAT-Seite.

### Neu: Automatische Verfolgung
- **Alle automatisch verfolgen**: Das Funkgerät stellt nacheinander jeden gemeldeten Satelliten ein, sobald er über 10° steht. Sind mehrere gleichzeitig da, lässt sich umschalten.
- Rauschsperre offen, solange ein Satellit hörbar ist, sonst zu. Nach dem Beenden gilt wieder die vorherige Einstellung.
- Transponder, Bake und Telemetrie eines Satelliten direkt per Knopf wählbar.
- Drehen am VFO läuft mit dem Doppler mit, Knopf „Sat-Frequenz“ führt zurück.

### Neu: Relaisbetrieb und IC-7300
- Eigene Seite *Relaisbetrieb* mit Relaisliste (Daten: DL3EL), Umkreis, Bandfilter, Ablage, Ton und Scan.
- **ICOM IC-7300** als zweites Funkgerät über eine Brücke auf dem Mac (USB): Umschalter im Menü, Seite *Funkgeräte*, eingebauter Tuner, Leistungsgrenze und digitale Betriebsarten. Einrichtung: `tools/ic7300/`.

### Übersicht, Karte und Digital
- Alle Objekte des Katalogs als bewegter Schwarm um die Erde, nach Gruppen hervorhebbar.
- Uhr bis zum nächsten Abruf der Bahndaten. Die Ortszeit ist nicht mehr fälschlich als UTC beschriftet.
- Karte unter *Überflüge*: Bahn von Anfang an sichtbar, Satellit in Echtzeit, Vorschau des Durchgangs. Bisher blieb sie leer, bis man eine Zeile anklickte.
- Digitale Betriebsarten: bereits gearbeitete Stationen sind rot markiert, auch in der Bandaktivität.

### Design
- Neues Erscheinungsbild in Mint und Petrol mit umrahmten Boxen, einheitlichen Schriftgrößen und Animationen (abschaltbar über „Bewegung reduzieren“ im Betriebssystem).
- Neues Logo, neue Symbole für Browser und Startbildschirm.
- Schrift und Kartendaten des Globus liegen lokal bei (Lizenzen: `app/static/vendor/LICENSES.txt`).

## 4.2.1 „Neptun“ – 17.11.2026

OrbitHub wird zur kleinen Funkstation: digitale Betriebsarten mit dem IC-705 und ein komplett neues Design.

### Neu: Digitale Betriebsarten (FT8, FT4, WSPR)
- Eigene Seite *Digitale Betriebsarten* im neuen Menübereich **Funkbetrieb**, alle Bänder von 160 m bis 70 cm.
- Empfang mit den WSJT-X-Decodern (Host-Dienst `digimode.service`), frühe Auswertung kurz nach Periodenende.
- Senden wie in WSJT-X: Doppelklick auf eine Station, CQ rufen, Auto-Sequenz bis RR73/73, ADIF-Logbuch (die letzten 10 QSOs immer sichtbar), auch Rufzeichen mit Präfix/Suffix.
- Display mit Frequenz, Po/ALC/SWR-Balken (live beim Senden), großem QSO-Feld mit Rufzeichen, Land, Entfernung, Richtung, Rapporten und der gerade laufenden Aussendung; das Gegenrufzeichen wird orange, sobald die Station antwortet.
- Länderzuordnung aus `cty.dat`, Bandwechsel werden in Bandaktivität und „Letzte Periode“ markiert, Rufzeichen im Wasserfall sauber untereinander.
- Automatischer Sendepegel über die ALC, je Band gemerkt.
- **TEST · SWR**: 5 s Dauerton mit Messung von SWR, Po und ALC.
- Sicherheit: Sendefreigabe je Band, QRG-Prüfung vor jeder Aussendung, Probelauf ohne PTT, **STOP** (Esc).
- Spots an PSK Reporter und WSPRnet.

### IC-705
- kappanhang-Erweiterung: Po, ALC und SWR über rigctld (`l METERS`), siehe `tools/rig/kappanhang-fixes.patch`.
- **⟳ Neu verbinden** auf IC-705- und Digital-Seite: startet kappanhang neu und nimmt den Digimode-Empfang wieder auf.
- IC-705-Seite aufgeräumt (gleich breite Spalten, gleich hohe Panels); Relais-Werte werden robust gelesen.

### Design
- Neues Erscheinungsbild im Stil der ISS-Instrumententafeln (US-Segment): rack-weiße Flächen, NASA-Blau, Warnstreifen, dunkle Seitenleiste und Fußzeile, Funk-Panels als dunkle Instrumententafeln.
