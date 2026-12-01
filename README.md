# 🍷 Fundstück

Schnelle Dateisuche im Bordeaux-Stil – für **Mac**, **Android** und (als Python-Skript) für Linux/Termux.
Kostenlos, ohne Werbung, ohne Internet: alles bleibt auf deinem Gerät.

## Herunterladen
Unter **Releases** liegen immer die neuesten Dateien:

| Datei | Für |
|---|---|
| `Fundstueck.dmg` | Mac (Apple-Chip und Intel), echte App ohne Browser |
| `Fundstueck-Mac.zip` | Mac, falls die DMG nicht will |
| `Fundstueck.apk` | Android 6 und neuer |
| `fundstueck.py` | Python-Version (Mac/Linux/Termux), auch mit Zugriff vom Handy über WLAN |

## Was es kann
- Suche nach Namen: enthält, beginnt mit, endet auf, genau, Platzhalter (`*.pdf`), reguläre Ausdrücke
- Filter: Art (Bilder, Videos, Musik, Dokumente …), Größe, Änderungsdatum
- **💽 Festplatten**: interne Platte, externe Festplatten, USB-Sticks, SD-Karten gezielt auswählen
- Treffer öffnen, im Finder zeigen, teilen, Pfad kopieren

## Erster Start am Mac
Die App ist nicht bei Apple registriert. Beim ersten Öffnen:
*Systemeinstellungen → Datenschutz & Sicherheit → „Dennoch öffnen“.*

## Aufbau
- `web/fundstueck.py` – Python-Version **und** Quelle der gemeinsamen Oberfläche
- `mac/` – native Mac-App (Swift, WKWebView)
- `android/` – native Android-App (Java, WebView)
- `.github/workflows/build.yml` – baut bei jedem Push DMG + APK und legt ein Release an
