#!/usr/bin/env python3
"""Findet (und entfernt auf Wunsch) Dateien in static/uploads, auf die nichts mehr verweist.

Warum: Das Redaktionssystem (Decap CMS) loescht beim Entfernen eines Eintrags nur den
Eintrag, nicht die hochgeladenen Bilder. Dadurch sammeln sich unverlinkte Dateien an,
die Speicher belegen und fuer die Redaktion unsichtbar sind.

Standard ist ein TROCKENLAUF: es wird nur berichtet, nichts geloescht.
Geloescht wird nur mit --anwenden, und nur innerhalb von static/uploads.

Geschuetzt sind:
  - Dateien, die juenger sind als die Schonfrist (--schonfrist-tage, Standard 14),
    gemessen am Zeitpunkt, an dem die Datei erstmals in Git eingecheckt wurde.
    Nicht eingecheckte Dateien gelten immer als neu.
  - Dateien, die in scripts/uploads-ausnahmen.txt stehen (ein Muster pro Zeile).
Nur Python-Standardbibliothek, kein Node/npm.
"""
import argparse
import fnmatch
import os
import subprocess
import sys
import time
import unicodedata
from urllib.parse import unquote

WURZEL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = "static/uploads"
# Hier wird nach Verweisen gesucht. Bewusst NICHT durchsucht: Begleitdokumente wie
# NOTIZEN-Inhalte.md und inhalte-alt/ - sie wuerden Dateien "am Leben halten",
# obwohl die Website sie nicht mehr verwendet.
SUCHORDNER = ["content", "data", "layouts", "static", "hugo.toml", "netlify.toml"]
TEXTENDUNGEN = (".md", ".yaml", ".yml", ".toml", ".html", ".css", ".js", ".json",
                ".txt", ".xml", ".svg", "_redirects", "_headers")
AUSNAHMEN = os.path.join(WURZEL, "scripts", "uploads-ausnahmen.txt")
PROTOKOLL = os.path.join(WURZEL, "scripts", "uploads-bereinigung-protokoll.log")


def normalisiere(text):
    # macOS speichert Umlaute in Dateinamen zerlegt (NFD), Inhalte meist zusammengesetzt (NFC).
    return unicodedata.normalize("NFC", text).lower()


def lese_text(pfad):
    try:
        with open(pfad, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def sammle_text():
    teile = []
    for eintrag in SUCHORDNER:
        voll = os.path.join(WURZEL, eintrag)
        if os.path.isfile(voll):
            teile.append(lese_text(voll))
            continue
        for ordner, unterordner, dateien in os.walk(voll):
            rel = os.path.relpath(ordner, WURZEL)
            if rel == UPLOADS or rel.startswith(UPLOADS + os.sep):
                unterordner[:] = []
                continue
            for name in dateien:
                if name.endswith(TEXTENDUNGEN):
                    teile.append(lese_text(os.path.join(ordner, name)))
    roh = "\n".join(teile)
    # Verweise koennen prozentkodiert sein (Leerzeichen als %20, Umlaute als %C3%A4 ...).
    return normalisiere(roh) + "\n" + normalisiere(unquote(roh))


def lade_einchecksekunden():
    # Ein einziger git-Aufruf fuer alle Uploads. Die Pfade werden normalisiert, weil Git
    # Umlaute in Dateinamen je nach Betriebssystem zerlegt (NFD) oder zusammengesetzt (NFC)
    # speichert - ein Abruf pro Datei mit dem "falschen" Namen fand sonst kein Datum.
    try:
        ausgabe = subprocess.run(
            ["git", "-c", "core.quotepath=off", "log", "--diff-filter=A", "--name-only",
             "--format=%ct", "--", UPLOADS],
            cwd=WURZEL, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}
    erste = {}
    zeit = None
    for zeile in ausgabe.splitlines():
        if zeile.isdigit():
            zeit = int(zeile)
        elif zeile and zeit is not None:
            schluessel = normalisiere(zeile)
            if schluessel not in erste or zeit < erste[schluessel]:
                erste[schluessel] = zeit
    return erste


def lade_ausnahmen():
    muster = []
    if os.path.isfile(AUSNAHMEN):
        for zeile in lese_text(AUSNAHMEN).splitlines():
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#"):
                muster.append(unicodedata.normalize("NFC", zeile).lower())
    return muster


def alle_uploads():
    basis = os.path.join(WURZEL, UPLOADS)
    for ordner, _, dateien in os.walk(basis):
        for name in dateien:
            if name.startswith("."):
                continue
            yield os.path.join(ordner, name)


def mb(byte):
    return "%.1f MB" % (byte / 1048576.0)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--anwenden", action="store_true", help="unverlinkte Dateien wirklich loeschen")
    p.add_argument("--schonfrist-tage", type=int, default=14)
    p.add_argument("--max-loeschen", type=int, default=30,
                   help="Sicherung: bricht ab, wenn mehr Dateien auf einmal geloescht werden muessten")
    args = p.parse_args()

    text = sammle_text()
    if "uploads/" not in text:
        print("ABBRUCH: Im Inhalt wurde kein einziger Verweis auf uploads/ gefunden - "
              "vermutlich ein Fehler beim Einlesen. Es wird nichts geloescht.", file=sys.stderr)
        return 2

    ausnahmen = lade_ausnahmen()
    einchecksekunden = lade_einchecksekunden()
    grenze = time.time() - args.schonfrist_tage * 86400
    verwaist, geschuetzt_neu, geschuetzt_ausnahme, verlinkt = [], [], [], 0

    for voll in sorted(alle_uploads()):
        rel_static = os.path.relpath(voll, os.path.join(WURZEL, "static"))   # uploads/...
        rel_uploads = os.path.relpath(voll, os.path.join(WURZEL, UPLOADS))   # ohne uploads/
        rel_repo = os.path.relpath(voll, WURZEL)
        groesse = os.path.getsize(voll)
        if normalisiere(rel_static) in text:
            verlinkt += 1
            continue
        if any(fnmatch.fnmatch(normalisiere(rel_uploads), m) for m in ausnahmen):
            geschuetzt_ausnahme.append((rel_repo, groesse))
            continue
        eingecheckt = einchecksekunden.get(normalisiere(rel_repo))
        if eingecheckt is None or eingecheckt > grenze:
            geschuetzt_neu.append((rel_repo, groesse))
            continue
        verwaist.append((rel_repo, groesse))

    def liste(titel, eintraege):
        print("\n%s: %d Dateien, %s" % (titel, len(eintraege), mb(sum(g for _, g in eintraege))))
        for pfad, g in eintraege:
            print("  %8s  %s" % (mb(g), pfad))

    print("Verlinkte Dateien (werden verwendet): %d" % verlinkt)
    liste("UNVERLINKT und aelter als %d Tage (Loeschkandidaten)" % args.schonfrist_tage, verwaist)
    liste("Unverlinkt, aber neu / nicht eingecheckt (geschuetzt durch Schonfrist)", geschuetzt_neu)
    liste("Unverlinkt, aber auf der Ausnahmeliste (geschuetzt)", geschuetzt_ausnahme)

    if not args.anwenden:
        print("\nTROCKENLAUF - es wurde nichts geloescht.")
        return 0
    if not verwaist:
        print("\nNichts zu bereinigen.")
        return 0
    if len(verwaist) > args.max_loeschen:
        print("\nABBRUCH: %d Dateien waeren zu loeschen, erlaubt sind automatisch hoechstens %d. "
              "Bitte per Hand pruefen." % (len(verwaist), args.max_loeschen), file=sys.stderr)
        return 3

    stempel = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + " UTC"
    zeilen = []
    for pfad, g in verwaist:
        os.remove(os.path.join(WURZEL, pfad))
        zeilen.append("%s  geloescht  %s  (%s, nicht mehr verlinkt)" % (stempel, pfad, mb(g)))
    # Leere Ordner innerhalb von static/uploads aufraeumen (den Hauptordner selbst nie).
    basis = os.path.join(WURZEL, UPLOADS)
    for ordner, _, _ in sorted(os.walk(basis), key=lambda x: -len(x[0])):
        if ordner != basis and not os.listdir(ordner):
            os.rmdir(ordner)
    with open(PROTOKOLL, "a", encoding="utf-8") as f:
        f.write("\n".join(zeilen) + "\n")
    print("\n%d Dateien geloescht, Protokoll: scripts/uploads-bereinigung-protokoll.log" % len(verwaist))
    return 0


if __name__ == "__main__":
    sys.exit(main())
