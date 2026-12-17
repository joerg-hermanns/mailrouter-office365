# MailRouter – Benutzerhandbuch

[[TOC]]

# Willkommen

MailRouter erledigt zwei Aufgaben für dich:

- **Mail-Regeln:** MailRouter liest Postfächer in Microsoft 365 und behandelt jede neue Mail nach Regeln. Eine Regel kann die Mail zum Beispiel in einen Ordner verschieben, weiterleiten, beantworten, in Teams melden oder löschen.
- **Mail-Reminder:** MailRouter schickt Erinnerungsmails vor einem Fälligkeitsdatum, zum Beispiel für Zertifikate, Lizenzen oder Wartungsverträge. Je näher das Datum rückt, desto öfter kommt die Erinnerung.

Die Oberfläche ist auf Englisch. In diesem Handbuch stehen die Begriffe der Oberfläche **fett** und in der englischen Schreibweise, damit du sie sofort wiederfindest.

> **Tipp:** Was du siehst, hängt von deiner Rolle ab (siehe *Rollen und Rechte*). Fehlt dir ein Menüpunkt aus diesem Handbuch, hast du dafür keine Berechtigung.

## Anmelden

Öffne die Adresse von MailRouter im Browser. Deine Administratorin oder dein Administrator gibt sie dir zusammen mit deinem Benutzernamen.

![Die Anmeldeseite](img/01-anmeldung.jpg "width=260")

1. Gib unter **Username** deinen Benutzernamen ein, unter **Password** dein Passwort.
2. Klicke auf **Log in**.

Ist Single Sign-on mit Microsoft eingerichtet, meldest du dich mit deinem Microsoft-Konto an.

## Aufbau der Oberfläche

![Das Dashboard mit Seitenmenü links und Kopfzeile oben](img/02-dashboard.jpg)

**Seitenmenü (links):** alle Seiten, in drei Gruppen:

| Gruppe | Seiten |
|---|---|
| **Mail-Rules** | Rules, Processed mails, Inbox check, Regex library, Clean-up |
| **Mail-Reminders** | Reminders, Templates, Customers, Mail recipients |
| **App-Settings** | Settings, Logs, Users, Access, Executors |

**Kopfzeile (oben):**

- links der Name der aktuellen Seite,
- der Zustand des Hintergrunddienstes, z. B. **Active · next run 18:25** (Klick öffnet das Dashboard),
- der Knopf für **hell / dunkel**,
- dein Name. Über das Menü dahinter erreichst du **Change password** und **Log out**.

**So funktionieren Listen und Formulare überall:**

- Oben in jeder Liste stehen die Filter: Suchfeld, Zustand und **Mailboxes ▾**. Aktive Filter erscheinen als kleine Schilder, die du mit ✕ entfernst.
- Ein farbiger Punkt vor jeder Zeile zeigt den Zustand: grün = aktiv, grau = abgeschaltet, rot = Fehler.
- Die Aktionen einer Zeile stecken im Menü **⋯** am Zeilenende. Die wichtigste Aktion (z. B. **✓ Done**) steht direkt sichtbar daneben.
- Lange Formulare zeigen links die Schritte. Du klickst dich mit **Next step ›** durch oder springst direkt in einen Schritt. **Show all sections** zeigt alles auf einer Seite.
- Unten im Formular stehen **Save** und **Cancel**. Links daneben siehst du, ob es ungespeicherte Änderungen gibt.
- Ein kleines **i** neben einem Feldnamen öffnet eine Hilfe zu diesem Feld.
- Bestätigungen wie „Rule saved.“ erscheinen kurz unten rechts.

## Rollen und Rechte

| Rolle | Darf |
|---|---|
| **Administrator** | alles: alle Postfächer, Einstellungen, Benutzer, Aufräumen, Kunden- und Empfängerlisten |
| **Power user** | Regeln und Reminder für die zugewiesenen Postfächer anlegen, ändern und löschen; Vorlagen pflegen |
| **Read-only** | Regeln, verarbeitete Mails, Inbox check, Reminder und Logs der zugewiesenen Postfächer ansehen |
| **Empfänger** (Anmeldung mit Mailadresse) | die Reminder sehen, bei denen die eigene Adresse Empfänger ist, und sie als erledigt markieren |

Jede Rolle darf einen Reminder mit **✓ Done** als erledigt markieren, wenn sie ihn sieht.

## Passwort und Darstellung

- **Passwort ändern:** Klicke oben rechts auf deinen Namen und dann auf **Change password**.
- **Hell / dunkel:** Der runde Knopf in der Kopfzeile schaltet zwischen *Auto* (wie dein System), *Light* und *Dark*. Die Wahl gilt auf allen Geräten.
- **Abmelden:** Name oben rechts → **Log out**.

# Dashboard

Das **Dashboard** ist die Startseite. Es zeigt auf einen Blick, ob alles läuft:

- die Statuszeile mit Dienst, nächstem Lauf und den aktiven Postfächern,
- Kacheln mit den verarbeiteten Mails, Fehlern und Mails ohne passende Regel (24 Stunden und 7 Tage),
- überfällige und bald fällige Reminder,
- Treffer pro Regel, Problemregeln und Mails ohne Regel nach Absender. Mit **+ Rule** legst du direkt eine Regel für diesen Absender an.

**Knöpfe oben rechts** (nur Administratoren):

| Knopf | Wirkung |
|---|---|
| **Run now** | startet sofort einen Lauf, statt auf den nächsten zu warten |
| **Pause** | hält die Verarbeitung an – auch Reminder und Aufräumen. Ein zweiter Klick setzt fort. |
| **⋯ → Dry run** | liest die Postfächer und zeigt, was passieren würde. Es wird nichts verändert. |
| **⋯ → Reload folders** | liest die Ordner neu ein, z. B. nachdem du in Outlook einen Ordner angelegt hast |
| **⋯ → Reprocess inbox …** | prüft alle Mails, die im Posteingang liegen, noch einmal gegen die Regeln |

# Mail-Regeln

## So arbeitet MailRouter

1. MailRouter liest die Postfächer in festen Abständen (meist jede Minute).
2. Für jede neue Mail prüft es die Regeln des Postfachs **der Reihe nach, nach Regelnummer**.
3. **Die erste passende Regel gewinnt.** Ihre Aktionen werden ausgeführt, dann wird die Mail in den Zielordner verschoben.
4. Scheitert eine Aktion, kommt die Mail in den **Fehlerordner**. Passt keine Regel, bleibt sie im Posteingang.

> **Merke:** Allgemeine Regeln gehören ans Ende (hohe Nummer), spezielle Regeln an den Anfang (niedrige Nummer). Sonst greift die allgemeine Regel zuerst.

## Die Regelliste

Unter **Mail-Rules → Rules** siehst du alle Regeln, gruppiert nach Postfach.

![Die Regelliste mit Filtern und den Regeln eines Postfachs](img/03-regeln.jpg)

- Pro Regel siehst du Nummer, Name, Bedingung, Aktionen, Zielordner und die **Treffer der letzten 30 Tage**.
- Mit den Filtern findest du z. B. abgeschaltete Regeln, Regeln mit Fehlern oder Regeln ohne Treffer.
- **+ New rule** legt eine neue Regel an, **+ Rule for this mailbox** eine Regel für genau dieses Postfach.
- **⇅ Renumber** nummeriert die Regeln eines Postfachs neu (10, 20, 30 …), ohne die Reihenfolge zu ändern.

Im Menü **⋯** oben findest du weitere Funktionen:

![Das Menü ⋯ der Regelliste](img/04-regeln-menue.jpg)

| Eintrag | Wirkung |
|---|---|
| **History** | alle Änderungen an Regeln, mit Benutzer und Zeit. **↺ Restore** holt eine alte Fassung oder eine gelöschte Regel zurück. |
| **Export (JSON)** | speichert die Regeln der gewählten Postfächer als Datei |
| **Test a sample mail …** | prüft eine ausgedachte Mail gegen die Regeln (siehe *Regeln testen*) |
| **Import …** | liest Regeln aus einer Datei ein |
| **Reload folders** | liest die Outlook-Ordner neu ein |

Im Menü **⋯** einer Regelzeile kannst du die Regel bearbeiten, duplizieren (⧉), ein- und ausschalten oder löschen.

## Eine Regel anlegen

Klicke auf **+ New rule**. Das Formular führt dich durch die Schritte. Oben fasst die Karte **What this rule does** die Regel in einem Satz zusammen. So siehst du jederzeit, was die Regel tun wird.

### Schritt 1: General

![Schritt General mit der Zusammenfassung oben](img/05-regel-allgemein.jpg)

- **Rule name:** ein sprechender Name, z. B. „Lieferantenrechnungen“.
- **Mailbox:** das Postfach, für das die Regel gilt. Eine Regel gehört immer zu genau einem Postfach.
- **No.:** die Regelnummer. Sie bestimmt die Reihenfolge.
- **Rule is active:** nur aktive Regeln werden angewendet.

### Schritt 2: Condition

Hier legst du fest, **welche Mails** die Regel trifft.

![Schritt Condition](img/06-regel-bedingung.jpg)

| Feld | Beispiel | Bedeutung |
|---|---|---|
| **Senders** | `rechnung@lieferant.de` | genau diese Adresse |
| | `*@lieferant.de` | alle Adressen dieser Domain |
| | `name:*Backup*` | Anzeigename enthält „Backup“ |
| | `*` | jeder Absender |
| **Keywords** | `Rechnung; Invoice` | Wörter im Betreff und/oder Text. *any* = eines davon reicht, *all* = alle müssen vorkommen. |
| **Inbox tab** | *Focused only* | nur Mails aus „Relevant“ oder „Sonstige“ |
| **Attachments** | `*.pdf` | nur Mails mit passendem Anhang |
| **Time** | Mo–Fr 18:00–07:00 | nur Mails, die in diesem Zeitraum ankommen |

Mehrere Einträge trennst du mit `;`. Für komplexe Bedingungen schaltest du von **Simple** auf **Detailed**. Dann kannst du Teilregeln mit **AND** / **OR** und Klammern verknüpfen.

### Schritt 3: Search regex (optional)

Hier wählst du einen Suchausdruck aus der **Regex library**. Er holt Werte aus der Mail, z. B. eine Bestellnummer. Diese Werte kannst du dann als Platzhalter in den Aktionen verwenden, z. B. `{regex-order}`. Eigene Suchausdrücke schreiben nur Administratoren.

### Schritt 4: Actions

Hier legst du fest, **was mit der Mail passiert**. Jede Aktion ist eine Karte mit einem Schalter. Schaltest du sie ein, öffnen sich darunter ihre Einstellungen.

![Schritt Actions – hier ist forward eingeschaltet](img/07-regel-aktionen.jpg)

| Aktion | Wirkung |
|---|---|
| **move** | Mail nur in den Zielordner verschieben |
| **forward** | Mail mit Anhängen weiterleiten, dein Text steht oben |
| **send_mail** | eine neue Mail schicken, z. B. eine Info an das Team |
| **reply** | dem Absender antworten (nicht bei automatischen Mails wie Abwesenheitsnotizen oder Newslettern) |
| **teams** | eine Nachricht in einen Teams-Kanal posten |
| **messagerouter** | ein Pop-up auf Windows-Rechnern anzeigen |
| **webhook** | die Mail-Daten an ein anderes System schicken (z. B. Ticketsystem) |
| **executor** | einen Befehl auf einem Windows-Rechner ausführen |
| **delete** | die Mail löschen statt verschieben (in *Gelöschte Elemente* oder endgültig) |

Mehrere Aktionen lassen sich kombinieren, z. B. **teams** + **move**. In Betreff und Text setzt du Platzhalter ein. Ein Klick auf einen Platzhalter fügt ihn an der Cursorposition ein:

| Platzhalter | wird ersetzt durch |
|---|---|
| `{subject}` | Betreff der Mail |
| `{sender}` / `{sender_name}` | Adresse / Name des Absenders |
| `{received}` | Empfangszeit |
| `{preview}` / `{body}` | Textanfang / ganzer Text |
| `{rule}` / `{mailbox}` | Name der Regel / Postfach |
| `{link}` | Link, der die Mail in Outlook im Web öffnet |

Mit `{body:500}` begrenzt du einen Platzhalter auf 500 Zeichen.

Mit doppelten eckigen Klammern erscheint ein Textteil nur, wenn seine Platzhalter einen Wert haben: `[[Auftrag: {regex-order}]]`. Mehr dazu unter *Text nur bei vorhandenem Wert* im Kapitel Mail-Reminder.

Gut zu wissen:

- Suchmuster mit `re:` und verschachtelten Wiederholungen wie `(a+)+` lehnt MailRouter beim Speichern ab. Solche Muster können die Verarbeitung aller Postfächer minutenlang blockieren.
- Nur Administratoren dürfen einen Absender (`from`) außerhalb deiner Postfächer eintragen und Webhooks oder Teams-Kanäle mit Adressen im eigenen Netz verwenden.

Unten in jeder Aktion kannst du ein **Limit** setzen, z. B. höchstens 10 Weiterleitungen pro 60 Minuten. So verhinderst du eine Mailflut.

### Schritt 5: Folders

- **Target folder:** wohin die Mail nach erfolgreicher Verarbeitung kommt.
- **Error folder:** wohin sie kommt, wenn eine Aktion scheitert.
- Zusätzlich kannst du die Mail beim Verschieben als gelesen markieren, eine Outlook-Kategorie, eine Kennzeichnung oder eine Wichtigkeit setzen.

Fehlt ein Ordner in der Liste, lege ihn in Outlook an und klicke auf **↻ Reload folders**.

### Schritt 6: Advanced

Zusätzliche Parameter als JSON, z. B. eine Kopie an eine weitere Adresse: `{"cc": ["chef@firma.de"]}`. Meist bleibt das Feld leer.

### Schritt 7: History

Hier siehst du jede Änderung an dieser Regel. Zeigst du auf ein geändertes Feld, siehst du *alt → neu*.

Speichere die Regel zum Schluss mit **Save**. Sie gilt ab dem nächsten Lauf.

## Regeln testen

**Bevor eine Regel scharf geschaltet wird, teste sie.** Dafür gibt es zwei Wege. Beide verändern nichts.

**Test a sample mail** (Menü **⋯** der Regelliste): Du gibst Absender, Betreff und Text einer ausgedachten Mail ein und klickst auf **Test**. MailRouter zeigt, welche Regel greifen würde und was sie täte.

![Testmail: die Regel „Supplier invoices“ würde greifen](img/08-testmail.jpg)

**▶ Simulate** (oben in der Regelliste): MailRouter liest die neuesten echten Mails im Posteingang und zeigt für jede, welche Regel greifen würde und welche weiteren Regeln ebenfalls passen.

## Verarbeitete Mails

Unter **Mail-Rules → Processed mails** steht jede Mail, die MailRouter bearbeitet hat, die neueste zuerst.

![Liste der verarbeiteten Mails](img/09-verarbeitete-mails.jpg)

| Zustand | Bedeutung |
|---|---|
| **Done** | Regel hat gegriffen, Mail wurde verschoben |
| **Deleted** | Regel hat die Mail gelöscht |
| **No rule** | keine Regel passte, Mail bleibt im Posteingang |
| **Error** | eine Aktion ist gescheitert, Mail liegt im Fehlerordner |

- **Open ↗** öffnet die Mail in Outlook im Web, dort wo sie jetzt liegt.
- **⋯ → Process again** holt eine Mail aus dem Fehlerordner zurück in den Posteingang. Beim nächsten Lauf wird sie neu verarbeitet. Das ist sinnvoll, nachdem du die Ursache behoben hast.

## Inbox check

Unter **Mail-Rules → Inbox check** siehst du die Mails, die **gerade im Posteingang liegen**, und wie MailRouter jede davon sieht. Hier suchst du, wenn du fragst: „Warum wurde diese Mail nicht verarbeitet?“

![Inbox check mit den Schnellfiltern oben](img/10-inbox-check.jpg)

| Anzeige | Bedeutung |
|---|---|
| **Done** | bereits verarbeitet |
| **No rule** | geprüft, aber keine Regel passt. Leg eine an oder erweitere eine bestehende. |
| **would match: …** | eine Regel passt inzwischen, die Mail kam aber vor der Regel an |
| **Ignored – received before start date** | älter als der Start von MailRouter. Ein Administrator kann sie mit **Reprocess inbox** nachholen. |

Die Schilder über der Liste (z. B. *Focused · No rule 2*) filtern mit einem Klick. Das **i** am Zeilenende zeigt Details zum Absender.

## Regex library

Unter **Mail-Rules → Regex library** pflegen Administratoren Suchausdrücke mit Namen und Beschreibung. Alle anderen wählen sie im Regelformular nur aus. Ändert ein Administrator einen Ausdruck, gilt das für alle Regeln, die ihn nutzen.

## Aufräumen (Clean-up)

Unter **Mail-Rules → Clean-up** (nur Administratoren) legst du pro Postfach fest, aus welchen Ordnern alte Mails gelöscht werden, z. B. *Inbox/Done/Monitoring* nach 30 Tagen.

![Ordner-Aufräumen mit Uhrzeit und Ordnern pro Postfach](img/18-aufraeumen.jpg)

- **Runs daily at:** Uhrzeit des täglichen Laufs.
- **Older than:** Alter in Tagen, gezählt ab Empfang.
- **How:** *Deleted Items* (wiederherstellbar) oder *permanently* (endgültig).
- **Preview** zählt nur, was gelöscht würde. **🗑 Run clean-up now** löscht sofort.

> **Vorsicht:** Prüfe neue Einträge immer erst mit **Preview**. *permanently* gelöschte Mails sind weg.

# Mail-Reminder

## So funktionieren Reminder

Ein Reminder erinnert an eine Aufgabe mit Fälligkeitsdatum, z. B. „Zertifikat mail.example.com erneuern bis 01.03.2027“.

1. Ab einem Startzeitpunkt (z. B. 30 Tage vorher) schickt MailRouter Erinnerungsmails an die Empfänger.
2. Je näher das Datum rückt, desto öfter kommt eine Mail (z. B. erst wöchentlich, in der letzten Woche täglich).
3. Ist die Aufgabe erledigt, klickt jemand auf **✓ Done**. Das neue Fälligkeitsdatum ist dann *heute + normales Intervall* (z. B. 365 Tage), und der Kreislauf beginnt von vorn.
4. Bleibt die Aufgabe liegen, kann MailRouter nach einigen Tagen zusätzlich an eine Eskalationsstelle schreiben, z. B. an die Teamleitung.

Absender ist immer das Postfach des Reminders. Der Text kommt aus einer **Vorlage** (Template).

## Die Reminder-Liste

Unter **Mail-Reminders → Reminders** siehst du alle Reminder, gruppiert nach Postfach und Kunde.

![Die Reminder-Liste](img/11-reminder-liste.jpg)

| Spalte | Inhalt |
|---|---|
| **Due** | Fälligkeitsdatum und Restzeit, z. B. „noch 76 Tage“ |
| **Interval** | normales Intervall und ab wann Mails kommen |
| **Recipients** | wer die Mails bekommt |
| **Next mail / Last mail** | nächster und letzter Versand |

**Filter:** Suche, Zustand (*overdue*, *due within 7 days*, *with errors* …), Kunde und Postfächer.

**Aktionen:**

| Knopf | Wirkung |
|---|---|
| **✓ Done** | Aufgabe erledigt, neues Fälligkeitsdatum = heute + Intervall |
| **⋯ → ✉ Send now** | Erinnerungsmail sofort schicken, ohne auf den Plan zu warten |
| **📅 Calendar (.ics)** | Kalenderdatei mit den Fälligkeiten der **gerade angezeigten** Reminder. Öffne sie in Outlook. |
| **Import …** | viele Reminder auf einmal aus einer CSV- oder Excel-Datei einlesen (Beispieldatei im Dialog) |
| **+ New reminder** | neuen Reminder anlegen |

> **Tipp:** Setze erst die Filter, z. B. einen Kunden, und lade dann den Kalender. So bekommst du nur die Termine dieses Kunden.

## Einen Reminder anlegen

Klicke auf **+ New reminder**. Das Formular hat diese Schritte:

| Schritt | Was du dort einträgst |
|---|---|
| **Reminder** | Name (z. B. der Zertifikatsname), Postfach, Kunde, aktiv |
| **Due date** | Fälligkeitsdatum, normales Intervall, Uhrzeit |
| **Message** | Vorlage, Anweisungen, Empfänger |
| **Sending** | ab wann und wie oft Mails kommen |
| **Escalation** | wer nach Fälligkeit zusätzlich informiert wird |
| **Done notification** | wer eine Mail bekommt, wenn jemand **Done** klickt |
| **Done** | als erledigt markieren |
| **History** | was wann passiert ist |

### Due date

![Schritt Due date](img/12-reminder-faelligkeit.jpg)

- **Due date:** wann die Aufgabe das nächste Mal fällig ist.
- **Normal interval:** wie oft die Aufgabe normalerweise anfällt, in Tagen (365 = jährlich). Verschiebst du das Fälligkeitsdatum, bleibt das Intervall gleich.
- **Send time:** Uhrzeit, zu der die Mails an einem Versandtag rausgehen.

Unter den Feldern steht, wann die erste Erinnerung kommt.

### Message

![Schritt Message mit Vorlage, Anweisungen und Empfängern](img/13-reminder-nachricht.jpg)

- **Template:** die Vorlage für Betreff und Text. Sie ist Pflicht.
- **Instructions:** was nur für diesen Reminder gilt, z. B. wo das Zertifikat erneuert wird. Der Text erscheint in der Mail an der Stelle `{instructions}` der Vorlage. Fehlt `{instructions}` in der Vorlage, weist das Formular darauf hin.
- **👁 Preview** zeigt die Mail so, wie sie heute verschickt würde.
- **Recipients:** Hake die Empfänger an. Jeder bekommt eine eigene Mail. Die Liste pflegen Administratoren unter **Mail recipients**.

### Sending

![Schritt Sending: ab 30 Tagen wöchentlich, ab 7 Tagen täglich](img/14-reminder-versand.jpg)

- **Start sending:** wie viele Tage vor der Fälligkeit die erste Mail kommt.
- Darunter bis zu fünf Zeilen: *ab X Tagen vorher alle Y Tage*. Jede Zeile braucht weniger Tage als die darüber.
- Nach der Fälligkeit gilt die letzte Zeile weiter, bis jemand **Done** klickt.
- Pro Reminder geht höchstens eine Mail pro Tag raus.

### Escalation

**Escalate N days after the due date** und Empfänger: Ist der Reminder N Tage nach Fälligkeit noch offen, bekommen diese Empfänger jede weitere Erinnerung mit. Der Betreff beginnt dann mit „⚠ Eskalation:“. 0 schaltet die Eskalation ab.

### Done notification

![Schritt Done notification mit Betreff, Text und Platzhaltern](img/15-reminder-erledigt-info.jpg)

Hake Empfänger an, die erfahren sollen, dass die Aufgabe erledigt ist. Betreff und Text kannst du frei ändern. Lässt du sie leer, gilt der eingebaute Text. Ohne Empfänger wird keine Mail verschickt.

Speichere den Reminder mit **Save**. In der Leiste unten stehen außerdem **✉ Send now** und **✓ Done**.

## Platzhalter in Remindern

Ein Klick auf einen Platzhalter unter dem Textfeld fügt ihn ein. Zeigst du darauf, siehst du die Erklärung.

| Platzhalter | wird ersetzt durch |
|---|---|
| `{name}` | Name des Reminders |
| `{customer}` | Kunde |
| `{username}` | Anzeigename des Empfängers |
| `{target}` | Fälligkeitsdatum |
| `{days}` / `{status}` | Resttage als Zahl / als Text („noch 5 Tage“, „heute fällig“) |
| `{span}` | normales Intervall in Tagen |
| `{instructions}` | Anweisungen des Reminders |
| `{link}` | Link zum Reminder in MailRouter, mit **Done**-Knopf |
| `{customer_firstname}`, `{customer_lastname}`, `{customer_position}`, `{customer_phone}`, `{customer_mobile}`, `{customer_email}` | Ansprechpartner des Kunden aus der Kundenliste |
| `{done_by}`, `{done_at}`, `{old_target}` | nur in der Done-Benachrichtigung: wer, wann, altes Datum |

### Text nur bei vorhandenem Wert

Manche Platzhalter sind nicht immer gefüllt, z. B. die Handynummer eines Ansprechpartners. Damit dann keine halbe Zeile wie „Handy: “ in der Mail steht, setzt du den Textteil in doppelte eckige Klammern:

| Du schreibst | Handynummer vorhanden | Handynummer leer |
|---|---|---|
| `Handy: {customer_mobile}` | Handy: 0170 1234567 | Handy: |
| `[[Handy: {customer_mobile}]]` | Handy: 0170 1234567 | *(nichts)* |

So geht’s:

1. Markiere im Textfeld den Teil, z. B. `Handy: {customer_mobile}`.
2. Klicke bei den Platzhaltern auf **[[ … ]]**. Der Teil wird eingeklammert.

Gut zu wissen:

- Der Teil erscheint nur, wenn **alle** Platzhalter darin einen Wert haben.
- Steht der Teil allein in einer Zeile, verschwindet die ganze Zeile. So entstehen keine Leerzeilen.
- Das funktioniert überall, wo es Platzhalter gibt: in Vorlagen, Anweisungen, Betreffs, in der Done-Benachrichtigung und in den Aktionen der Regeln.
- Klammern ohne Platzhalter darin bleiben unverändert stehen.
- Prüfe das Ergebnis mit **👁 Preview**. In der Vorschau einer Vorlage sind alle Kontaktfelder mit Beispielwerten gefüllt.

## Vorlagen (Templates)

Unter **Mail-Reminders → Templates** pflegst du die Vorlagen. Ändere die Vorlage, und die nächste Mail aller Reminder mit dieser Vorlage ändert sich mit.

![Eine Vorlage bearbeiten](img/16-vorlage.jpg)

- **Subject:** Betreff mit Platzhaltern. Leer = Name des Reminders mit Resttagen.
- **Text format:** *Plain text* oder *Markdown*. Markdown wird als formatierte HTML-Mail verschickt (`**fett**`, Listen, Links, Tabellen).
- **Wer darf sie nutzen:** nur du, ausgewählte Benutzer oder alle. Andere können eine geteilte Vorlage nutzen und duplizieren, aber nicht ändern.
- Eine Vorlage, die noch von einem Reminder genutzt wird, lässt sich nicht löschen.

## Kunden (Customers)

Unter **Mail-Reminders → Customers** (nur Administratoren) pflegst du die Kundenliste mit Ansprechpartner. Die Kontaktdaten stehen in Remindern als Platzhalter zur Verfügung.

![Einen Kunden mit Ansprechpartner bearbeiten](img/17-kunde.jpg)

- **Name** und **Note** (z. B. Kundennummer),
- **Contact person:** Name, Vorname, Position, Telefon, Handy, Mailadresse,
- **Who may pick it:** welche Benutzer den Kunden im Reminder auswählen dürfen.

In der Kundenliste zeigt eine Zahl, wie viele Reminder es zu dem Kunden gibt. Ein Klick darauf öffnet die Reminder-Liste, gefiltert auf diesen Kunden.

## Mail-Empfänger (Mail recipients)

Unter **Mail-Reminders → Mail recipients** (nur Administratoren) steht die Liste der Adressen, an die Reminder gehen dürfen: Adresse, Anzeigename (für `{username}`), aktiv und wer sie nutzen darf. Eine geänderte Adresse gilt sofort für alle Reminder.

## Deine Reminder als Empfänger

Meldest du dich mit deiner Mailadresse an, siehst du alle Reminder, bei denen du Empfänger bist, auch ohne Zugriff auf das Postfach.

![Ansicht für Empfänger: nur lesen und Done](img/20-empfaenger.jpg)

- Du kannst jeden Reminder öffnen und lesen, aber nicht ändern.
- Ist die Aufgabe erledigt, klicke auf **✓ Done**.
- Der Link `{link}` in der Erinnerungsmail führt dich direkt zum Reminder.

# Einstellungen (Administratoren)

Unter **App-Settings** finden Administratoren die Verwaltung:

![Einstellungen mit dem Abschnittsmenü links](img/19-einstellungen.jpg)

| Seite | Inhalt |
|---|---|
| **Settings** | Name und Logo, Postfächer und Ordner, Verarbeitung, Benachrichtigungen, Reminder-Vorgaben, Monitoring, Message Router, Backup |
| **Logs** | Protokoll in Echtzeit, mit Filter und Download. Power user und Read-only sehen hier die Einträge ihrer Postfächer. |
| **Users** | Benutzer anlegen, Rolle und Postfächer zuweisen |
| **Access** | aus welchen Netzen MailRouter erreichbar ist |
| **Executors** | Windows-Rechner, auf denen Regeln Befehle ausführen |

Unter **Settings → Reminder defaults** legen Administratoren fest, mit welcher Vorlage, welchem Versandplan und welchem Datumsformat neue Reminder starten.

# Häufige Fragen

**Eine Mail wurde nicht verarbeitet. Was tun?**
Öffne **Inbox check** und suche die Mail. Dort steht der Grund. Meist ist es *No rule* (keine Regel passt) oder *received before start date*.

**Eine Mail liegt im Fehlerordner.**
Suche sie unter **Processed mails**. In der Zeile steht die Fehlermeldung. Behebe die Ursache und wähle **⋯ → Process again**.

**Die falsche Regel greift.**
Teste mit **Test a sample mail**. Greift eine allgemeinere Regel zuerst, gib der speziellen Regel eine niedrigere Nummer.

**Ein neuer Outlook-Ordner fehlt in der Auswahl.**
Klicke auf **↻ Reload folders**.

**Ich habe eine Regel versehentlich geändert oder gelöscht.**
**Rules → ⋯ → History**, die alte Fassung suchen, **↺ Restore**.

**Die Erinnerungsmail soll sofort raus.**
Im Reminder **✉ Send now** klicken.

**Ich will die Fälligkeiten in meinem Kalender sehen.**
In der Reminder-Liste filtern, dann **📅 Calendar (.ics)** laden und die Datei in Outlook öffnen.

# Begriffe

| Oberfläche | Bedeutung |
|---|---|
| Rule | Regel |
| Mailbox | Postfach |
| Sender | Absender |
| Keywords | Suchwörter |
| Target folder / Error folder | Zielordner / Fehlerordner |
| Processed mails | verarbeitete Mails |
| Inbox check | Posteingangsprüfung |
| Focused / Other | Relevant / Sonstige (Outlook-Posteingang) |
| Clean-up | Aufräumen alter Mails |
| Reminder | Erinnerung |
| Due date | Fälligkeitsdatum |
| Normal interval | normales Intervall |
| Template | Vorlage |
| Instructions | Anweisungen |
| Recipients | Empfänger |
| Escalation | Eskalation |
| Done | erledigt |
| Customer | Kunde |
