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

Ist Single Sign-on eingerichtet, klickst du stattdessen auf **Sign in with Microsoft** und meldest dich mit deinem Microsoft-Konto an.

Nach der Anmeldung landen Administratoren auf dem **Dashboard**, alle anderen auf der Regelliste (**Rules**).

> **Gut zu wissen:** Nach 30 Fehlversuchen in 10 Minuten wird ein Benutzername vorübergehend gesperrt. Warte dann etwa zehn Minuten.

## Aufbau der Oberfläche

![Das Dashboard mit Seitenmenü links und Kopfzeile oben](img/02-dashboard.jpg)

**Seitenmenü (links):** alle Seiten, in drei Gruppen. Auf kleinen Bildschirmen öffnest du es mit ☰.

| Gruppe | Seiten |
|---|---|
| **Mail-Rules** | Rules, Processed mails, Inbox check, Regex library, Clean-up, Deduplicate |
| **Mail-Reminders** | Reminders, Templates, Customers, Mail recipients |
| **App-Settings** | Settings, Logs, Users, Access, Executors |

**Kopfzeile (oben):**

- links der Name der aktuellen Seite,
- nur für Administratoren: der Zustand des Hintergrunddienstes, z. B. **Active · next run 18:25** (Klick öffnet das Dashboard),
- der Knopf für **hell / dunkel**,
- dein Name. Über das Menü dahinter erreichst du **Change password** und **Log out**.

**So funktionieren Listen und Formulare überall:**

- Oben in jeder Liste stehen die Filter: Suchfeld, Zustand und bei mehreren Postfächern **Mailboxes ▾**. Aktive Filter erscheinen als kleine Schilder, die du mit ✕ entfernst.
- Ein farbiger Punkt vor jeder Zeile zeigt den Zustand: grün = aktiv, grau = abgeschaltet, rot = Fehler.
- Die Knöpfe einer Zeile stehen am Zeilenende: der wichtigste als Text (z. B. **Preview**, **✓ Done**, **Open ↗**), die übrigen als kleine Symbole. Fährst du mit der Maus darüber, zeigt ein Hinweis, was das Symbol tut:

  | Symbol | Bedeutung |
  |---|---|
  | Stift | **Edit** – bearbeiten |
  | Pause-Zeichen | **Disable** – abschalten |
  | Ein-Schalter | **Enable** – einschalten |
  | Dreieck (Play) | **Run now** – sofort einmal ausführen |
  | Auge | **Preview** – nur ansehen, nichts ändern |
  | zwei Blätter | **Duplicate** – Kopie anlegen |
  | Papierflieger | **Send now** – sofort senden |
  | Kreispfeile | **Process again** – noch einmal verarbeiten |
  | Reagenzglas | **Test** / **Link test** |
  | Papierkorb | **Delete** / **Remove** – mit Rückfrage |
- Lange Formulare zeigen links die Schritte. Du klickst dich mit **Next step ›** und **‹ Back** durch oder springst direkt in einen Schritt. **Show all sections** zeigt alles auf einer Seite.
- Unten im Formular stehen **Save** und **Cancel**. Links daneben steht **Unsaved changes**, solange es ungespeicherte Änderungen gibt.
- Ein kleines **i** neben einem Feldnamen öffnet eine Hilfe zu diesem Feld.
- Bestätigungen wie „Rule saved.“ erscheinen kurz unten rechts. Warnungen und Fehler bleiben auf der Seite stehen.

## Rollen und Rechte

| Rolle | Darf |
|---|---|
| **Administrator** | alles: alle Postfächer, Dashboard, Einstellungen, Benutzer, Aufräumen, Regex library, Kunden- und Empfängerlisten |
| **Power user** | Regeln, Reminder und Deduplicate-Einträge für die zugewiesenen Postfächer anlegen, ändern und löschen; Vorlagen pflegen; Mails erneut verarbeiten lassen |
| **Read-only** | Regeln, verarbeitete Mails, Inbox check, Reminder, Deduplicate-Einträge und Logs der zugewiesenen Postfächer ansehen; Regeln mit einer Testmail prüfen |

**Reminder-Empfänger:** Ist dein Benutzername eine Mailadresse (bei Microsoft-Anmeldung immer), siehst du zusätzlich alle Reminder, an die deine Adresse Mails bekommt – auch ohne Zugriff auf deren Postfach. Wer sich zum ersten Mal mit Microsoft anmeldet, bekommt automatisch die Rolle **Read-only** ohne Postfächer.

Jeder, der einen Reminder sieht, darf ihn mit **✓ Done** als erledigt markieren. Ändern, sofort senden, abschalten und löschen dürfen nur Administratoren und Power user des Postfachs.

## Passwort und Darstellung

Klicke oben rechts auf deinen Namen und dann auf **Change password**. Die Seite hat zwei Teile:

- **Appearance:** *Automatic* (wie dein System), *Light* oder *Dark*. Die Wahl wird mit deinem Benutzer gespeichert und gilt auf allen Geräten. Der runde Knopf in der Kopfzeile schaltet ebenfalls um.
- **Password:** aktuelles Passwort und zweimal das neue (mindestens 8 Zeichen). Wer sich mit Microsoft anmeldet, ändert sein Passwort bei Microsoft, nicht hier.

![Darstellung und Passwort](img/24-konto.jpg)

**Abmelden:** Name oben rechts → **Log out**.

# Mail-Regeln

## So arbeitet MailRouter

1. MailRouter liest die Postfächer in festen Abständen (meist jede Minute).
2. Für jede neue Mail prüft es die Regeln des Postfachs **der Reihe nach, nach Regelnummer**.
3. **Die erste passende Regel gewinnt.** Ihre Aktionen werden nacheinander ausgeführt. Gelingen alle, kommt die Mail in den Zielordner.
4. Scheitert eine Aktion, kommt die Mail in den **Fehlerordner**. Passt keine Regel, bleibt sie im Posteingang (oder kommt in einen Ordner, den ein Administrator dafür eingestellt hat).

> **Merke:** Allgemeine Regeln gehören ans Ende (hohe Nummer), spezielle Regeln an den Anfang (niedrige Nummer). Sonst greift die allgemeine Regel zuerst.

## Die Regelliste

Unter **Mail-Rules → Rules** siehst du alle Regeln, gruppiert nach Postfach.

![Die Regelliste mit Filtern und den Regeln eines Postfachs](img/03-regeln.jpg)

- Pro Regel siehst du Nummer, Name, Bemerkung (**Note**), Aktionen (als Symbole, der Name erscheint beim Zeigen), Zielordner und unter **Hits** die Treffer der letzten 30 Tage. Die Bedingung selbst steht nicht in der Liste, damit sie übersichtlich bleibt. Du siehst sie in der Regel unter **Condition**.
- **Suche:** findet Name, Bemerkung, Absender, Suchwort, Label, Aktion, Ordner und Empfänger – auch wenn diese nicht in der Liste stehen.
- **Zustand:** z. B. *disabled only*, *with errors*, *no hit in 30 days*, *never hit*, *actions failed in 30 days*, *with watch* oder *watch: no mail for too long*.
- Regeln mit Wächter zeigen unter dem Namen ein Auge 👁 mit *last mail 3 h ago*, *waiting for the first mail* oder – rot – *no mail for 31 h* (siehe *Schritt 5: Watch*).
- **Mailboxes ▾** und **Actions ▾** zeigen nur Regeln bestimmter Postfächer oder mit bestimmten Aktionen.
- **+ New rule** legt eine neue Regel an, **+ Rule for this mailbox** eine Regel für genau dieses Postfach.
- **⇅ Renumber** nummeriert die Regeln eines Postfachs neu (z. B. 10, 20, 30 …), ohne die Reihenfolge zu ändern.
- **▶ Simulate** prüft echte Mails gegen die Regeln (siehe *Regeln testen*). Administratoren sehen daneben **⟳ Reprocess inbox …**.

Im Menü **⋯** oben findest du weitere Funktionen:

![Das Menü ⋯ der Regelliste](img/04-regeln-menue.jpg)

| Eintrag | Wirkung |
|---|---|
| **History** | alle Änderungen an Regeln (siehe *Änderungen zurückholen*) |
| **Export (JSON)** | speichert die Regeln der gewählten Postfächer als Datei |
| **Test a sample mail …** | prüft eine ausgedachte Mail gegen die Regeln (siehe *Regeln testen*) |
| **Import …** | liest Regeln aus einer Datei ein (siehe *Regeln exportieren und importieren*) |
| **↻ Reload folders** | liest die Outlook-Ordner neu ein |

Am Ende jeder Regelzeile stehen die Symbole zum Bearbeiten (**Edit**), Ein- und Ausschalten (**Enable** / **Disable**), Duplizieren (**Duplicate**) und Löschen (**Delete**, mit Rückfrage).

## Eine Regel anlegen

Klicke auf **+ New rule**. Das Formular führt dich durch die Schritte. Die Karte **What this rule does** fasst die Regel in einem Satz zusammen und ändert sich beim Tippen mit. So siehst du jederzeit, was die Regel tun wird.

### Schritt 1: General

![Schritt General mit der Zusammenfassung oben](img/05-regel-allgemein.jpg)

- **Rule name:** ein sprechender Name, z. B. „Lieferantenrechnungen“.
- **Mailbox:** das Postfach, für das die Regel gilt. Eine Regel gehört immer zu genau einem Postfach. Du kannst nur deine eigenen Postfächer wählen.
- **No.:** die Regelnummer. Sie bestimmt die Reihenfolge.
- **Note:** eine freie Bemerkung, z. B. wofür die Regel da ist oder wer sie haben wollte. Sie steht in der Regelliste in der Spalte **Note** und wird von der Suche gefunden. Zeilenumbrüche bleiben erhalten.
- **Rule is active:** nur aktive Regeln werden angewendet.

### Schritt 2: Condition

Hier legst du fest, **welche Mails** die Regel trifft. Ein leeres Feld bedeutet „egal“.

![Schritt Condition](img/06-regel-bedingung.jpg)

| Feld | Beispiel | Bedeutung |
|---|---|---|
| **Senders** | `rechnung@lieferant.de` | genau diese Adresse |
| | `*@lieferant.de` | alle Adressen dieser Domain |
| | `@lieferant.de` | diese Domain samt Subdomains |
| | `name:*Backup*` | Anzeigename enthält „Backup“ |
| | `*` | jeder Absender |
| **Keywords** | `Rechnung` | Wort im Betreff und/oder Text, Groß-/Kleinschreibung egal |
| **Search keywords in** | *Subject and body* | wo gesucht wird: Betreff und Text, nur Betreff oder nur Text |
| **Keyword logic** | *at least one keyword (OR)* | eines reicht – oder *all keywords (AND)*: alle müssen vorkommen |
| **Attachments** | *only with attachments* | mit, ohne oder egal |
| **Attachment file names** | `*.pdf` | mindestens ein Anhang passt |

Schreibe in **Senders** und **Keywords** einen Eintrag pro Zeile (oder trenne mit `;`). Mit `re:` am Anfang schreibst du einen regulären Ausdruck, z. B. `re:Invoice\s+\d+`.

Unter **Weekdays, time, inbox tab and newsletter filter** (aufklappen) gibt es Einschränkungen für die ganze Regel:

- **Wochentage und Uhrzeit:** z. B. Mo–Fr 18:00–07:00, nur Mails, die in diesem Zeitraum ankommen.
- **Inbox tab (Focused Inbox):** *Focused only* oder *Other only* – nur Mails aus „Relevant“ oder „Sonstige“.
- **Only process if newsletter detected:** die Regel greift nur bei Newslettern und Massenmails.

Für komplexe Bedingungen schaltest du oben von **Simple** auf **Detailed**. Dann verknüpfst du mehrere Teilregeln mit **AND** / **OR** und Klammern, z. B. `(1 OR 2) AND 3`. Eine Regel kann bis zu 50 Teilregeln haben.

Jede Teilregel kann ein **Label** bekommen, z. B. den Namen des Kundensystems. Das Label steht als Überschrift über der Teilregel. In den Aktionen setzt du es mit `{match_label}` ein, z. B. Betreff `Backup OK: {match_label}`. So siehst du sofort, welche Teilregel gegriffen hat. **Processed mails** zeigt das Label ebenfalls, und die Suche dort findet es.

Jede Teilregel kann außerdem einen eigenen **Target folder on success** haben. Greift sie, verschiebt MailRouter die Mail in diesen Ordner statt in den Zielordner der Regel. Lässt du das Feld leer, gilt wie bisher der Zielordner der Regel. Greifen mehrere Teilregeln, zählt die erste mit eigenem Ordner. Die Auswahl funktioniert wie bei **Then: file the mail**: Du wählst einen Ordner des Postfachs oder legst mit **+ New folder …** einen neuen an. Er wird beim ersten Verschieben erstellt. Löscht die Regel die Mail (Aktion **delete**), ist das Feld ausgeblendet. In der Regelliste steht dann in der Spalte **Target** zusätzlich *+ own folders of sub-rules*.

Ein Klick auf die Überschrift klappt eine Teilregel auf oder zu. Zugeklappt siehst du nur das Label und eine Kurzfassung (Absender, Stichwörter). **Collapse all** und **Expand all** klappen alle auf einmal. Hat eine Regel mehr als drei Teilregeln, sind sie beim Öffnen zugeklappt.

### Schritt 3: Search regex (optional)

Hier wählst du einen Suchausdruck aus der **Regex library**. Er holt Werte aus der Mail, z. B. eine Bestellnummer. Diese Werte kannst du dann als Platzhalter in den Aktionen verwenden, z. B. `{regex-order}`, oder in **Keywords** vergleichen, z. B. `{order}=4711`. Mit **Test** probierst du den Ausdruck an einem Beispieltext aus. Eigene Suchausdrücke schreiben nur Administratoren.

### Schritt 4: Actions

Hier legst du fest, **was mit der Mail passiert**. Jede Aktion ist eine Karte mit einem Schalter. Schaltest du sie ein, öffnen sich darunter ihre Einstellungen.

![Schritt Actions – hier ist forward eingeschaltet](img/07-regel-aktionen.jpg)

| Aktion | Wirkung |
|---|---|
| **forward** | Mail mit Anhängen weiterleiten, dein Text steht oben |
| **send_mail** | eine neue Mail schicken, z. B. eine Info an das Team |
| **reply** | dem Absender antworten (nicht bei automatischen Mails wie Abwesenheitsnotizen, Unzustellbarkeitsberichten, Newslettern, Verteilerlisten oder „noreply“-Absendern) |
| **teams** | eine Nachricht in einen Teams-Kanal posten |
| **messagerouter** | ein Pop-up auf Windows-Rechnern anzeigen |
| **webhook** | die Mail-Daten an ein anderes System schicken (z. B. Ticketsystem) |
| **executor** | einen Befehl auf einem Windows- oder Linux-Rechner ausführen |

Schaltest du eine Aktion ein, trägt MailRouter in ihre leeren Felder **Subject** und **Message** den Standardtext ein, z. B. *New mail: {subject}* bei Teams. Du änderst ihn direkt, statt ihn neu zu tippen. Die Standardtexte legen Administratoren unter **Settings → Default texts** fest (siehe *Einstellungen*).
| **delete** | die Mail löschen statt verschieben (in *Gelöschte Elemente* oder endgültig) – erst, wenn alle anderen Aktionen geklappt haben |

Mehrere Aktionen lassen sich kombinieren, z. B. **teams** + **forward**. Schaltest du **keine** Aktion ein, wird die Mail nur abgelegt (siehe *Then: file the mail* unten).

In Betreff und Text setzt du Platzhalter ein. Unter jeder eingeschalteten Aktion steht dafür die Leiste **Insert**. Ein Klick fügt den Platzhalter in das zuletzt benutzte Feld dieser Aktion ein, an der Cursorposition (sonst ans Ende des Textes). Das **i** am Ende der Leiste klappt eine kurze Erklärung auf:

| Platzhalter | wird ersetzt durch |
|---|---|
| `{subject}` | Betreff der Mail |
| `{sender}` / `{sender_name}` | Adresse / Name des Absenders |
| `{received}` | Empfangszeit |
| `{preview}` / `{body}` | Textanfang / ganzer Text |
| `{rule}` / `{mailbox}` | Name der Regel / Postfach |
| `{match_label}` | Label der Teilregel(n), die gegriffen haben – mehrere mit Komma getrennt; leer bei einfachen Regeln |
| `{inbox_tab}` | Posteingangs-Register (Focused / Other) |
| `{link}` | Link, der die Mail in Outlook im Web öffnet |
| `{appinstance}` | Name dieser MailRouter-Installation |
| `{regex-NAME}` | Wert, den der Suchausdruck gefunden hat |

Mit `{body:500}` begrenzt du einen Platzhalter auf 500 Zeichen. Ein längerer Text wird gekürzt und endet mit „…“.

Mit doppelten eckigen Klammern erscheint ein Textteil nur, wenn seine Platzhalter einen Wert haben: `[[Auftrag: {regex-order}]]`. Mehr dazu unter *Text nur bei vorhandenem Wert* im Kapitel Mail-Reminder.

Unten in den meisten Aktionen kannst du ein **Limit** setzen, z. B. höchstens 10 Weiterleitungen pro 60 Minuten. So verhinderst du eine Mailflut. Ist das Limit erreicht, wird die Aktion übersprungen und die Mail trotzdem normal verschoben. Verschieben und Löschen haben kein Limit.

Gut zu wissen:

- Suchmuster mit `re:` und verschachtelten Wiederholungen wie `(a+)+` lehnt MailRouter beim Speichern ab. Solche Muster können die Verarbeitung aller Postfächer minutenlang blockieren.
- Jedes Suchmuster darf pro Mail höchstens **2 Sekunden** rechnen. Braucht es länger, bricht MailRouter es ab: Es zählt dann als „passt nicht“, seine Werte bleiben leer, und die Mail wird normal weiterverarbeitet, z. B. von der nächsten Regel. Unter **Processed mails** steht bei der Mail rot *regular expression stopped after 2 s …*.
- **Test** im Suchausdruck warnt mit **slow**, wenn das Muster zwar an deinem Beispiel schnell ist, aber sehr langsam wird, sobald ein späterer Teil der Mail fehlt. Typische Ursache sind viele `.*?` hintereinander. Abhilfe: Jeden Teil in eine atomare Gruppe `(?>…)` setzen, dann sucht das Muster für einen gefundenen Teil nicht noch einmal die ganze Mail ab.
- Nur Administratoren dürfen Webhooks oder Teams-Kanäle mit Adressen im eigenen Netz verwenden.

#### Then: file the mail

Unten im Schritt **Actions** legst du fest, was **nach** den Aktionen mit der Mail geschieht. Das gilt für jede Regel, auch für eine ohne Aktion: Haben alle Aktionen geklappt, kommt die Mail in den Zielordner.

![Then: file the mail – Zielordner, Mark as read und Fehlerordner](img/07b-regel-ablegen.jpg)

- **Target folder on success:** wohin die Mail nach erfolgreicher Verarbeitung kommt. Die Liste zeigt die Ordner mit ihren **echten Namen** im Postfach, in einem deutschen Postfach also *Posteingang* statt *Inbox*.
- **+ New folder …** legt einen neuen Ordner an. Bei **Create the new folder under** wählst du, unter welchem Ordner er entstehen soll (vorgewählt ist der Posteingang). Darunter tippst du nur den Namen. Der Ordner wird beim ersten Treffer angelegt.

![Neuer Ordner: übergeordneten Ordner wählen und Namen eingeben](img/07c-neuer-ordner.jpg)

> **Gut zu wissen:** Ältere Regeln mit *Inbox/…* funktionieren auch in einem deutschen oder spanischen Postfach. MailRouter erkennt *Inbox*, *Archive*, *Sent Items*, *Deleted Items*, *Junk Email* und *Drafts* (und die deutschen Namen) in jeder Sprache. Im Formular erscheinen sie mit dem echten Namen.
- **Mark as read when moving:** Mail beim Verschieben als gelesen markieren.
- **Categories, flag and importance** (aufklappen): Outlook-Kategorien hinzufügen, eine Kennzeichnung oder eine Wichtigkeit setzen.
- **Error folder:** wohin die Mail kommt, wenn eine Aktion scheitert. Leer = Standard-Fehlerordner aus den Einstellungen.

Ist **delete** eingeschaltet, gibt es keinen Zielordner – die Mail wird stattdessen gelöscht. Fehlt ein Ordner, den du in Outlook angelegt hast, in der Liste, klicke auf **↻ Reload folders**.

### Schritt 5: Watch (optional) – ausbleibende Mails bemerken

Normalerweise handelt eine Regel, **wenn** eine Mail kommt. Mit dem Wächter (**Watch**) bemerkt sie auch das Gegenteil: dass eine erwartete Mail **ausbleibt**.

**Beispiel:** Deine Datensicherung schickt jede Nacht eine Mail mit *[Success]* im Betreff. Eine Regel löscht diese Mails, damit sie den Posteingang nicht füllen. Schaltest du bei dieser Regel den Wächter ein, meldet MailRouter sich, wenn 26 Stunden lang keine *[Success]*-Mail mehr kam – dann ist die Sicherung ausgefallen oder fehlgeschlagen.

![Schritt Watch: Alarm nach 26 Stunden, Wiederholung, Zeitfenster und Alarm-Aktionen](img/29-waechter.jpg)

Schalte **Alert when no mail arrives** ein. Erst dann erscheinen die Einstellungen:

| Feld | Bedeutung |
|---|---|
| **Alert after** | nach wie vielen Stunden ohne passende Mail alarmiert wird |
| **Repeat every** | den Alarm alle N Stunden wiederholen, solange keine Mail kommt. 0 = nur einmal |
| **Only alert on** | Wochentage und Uhrzeit, in denen Alarme hinausgehen (optional). Außerhalb wartet ein fälliger Alarm bis zum Beginn des Fensters. Die Stunden zählen trotzdem durchgehend. |
| **Alert actions** | wie alarmiert wird: **send_mail**, **teams**, **webhook**, **executor** oder **messagerouter** – jede Aktion mit eigenen Empfängern, eigenem Betreff und Text |
| **Send “back again”** | meldet über dieselben Kanäle, wenn nach einem Alarm wieder eine Mail kommt – mit eigenem Betreff und Text |

In Betreff und Text kannst du diese Platzhalter verwenden: `{rule}` (Name der Regel), `{match_label}` (Label der Teilregel, siehe unten – leer, wenn die Regel als Ganzes überwacht wird), `{mailbox}`, `{last_seen}` (Eingang der letzten Mail), `{silent_hours}` (Stunden ohne Mail) und `{threshold}` (der Wert aus **Alert after**). Beim Einschalten trägt MailRouter die Standardtexte aus **Settings → Default texts** ein; lässt du ein Feld leer, nimmt MailRouter beim Senden ebenfalls den Standardtext.

> **Wichtig – die Reihenfolge der Regeln zählt:** Der Wächter sieht nur Mails, die **seine** Regel bekommt. Es gilt immer die **erste passende Regel**. Nimmt eine Regel mit niedrigerer Nummer die *[Success]*-Mails vorher weg (z. B. eine allgemeine Regel für alle Mails des Backup-Absenders), bekommt die Wächter-Regel nie eine Mail und meldet nach Ablauf der Zeit Alarm. Gib der Wächter-Regel deshalb eine niedrigere Nummer als allgemeinere Regeln und prüfe sie mit **▶ Simulate**.

**So zählt der Wächter:**

- Er startet mit der **ersten Mail nach dem Einschalten**. Bis dahin zeigt die Regelliste *waiting for the first mail*. So gibt es keinen Alarm, wenn die erste Sicherung erst in ein paar Tagen läuft.
- Gezählt wird ab dem **Eingang** der letzten Mail, nicht ab der Verarbeitung. Holt MailRouter nach einer Pause liegengebliebene Mails nach, entsteht kein falscher Alarm.
- Schaltest du den Wächter oder die Regel aus, vergisst er alles. Nach dem Wiedereinschalten wartet er wieder auf die erste Mail.
- **Probleme von MailRouter selbst gehen vor:** Kann ein Postfach nicht gelesen werden oder liegen dort noch unverarbeitete Mails, prüft der Wächter dieses Postfach nicht. Während die Verarbeitung pausiert ist (**Pause**), gibt es keine Prüfung. Die Zeit, in der MailRouter nicht lief, zählt nicht gegen die Regel. Solche Störungen meldet die Überwachung von MailRouter selbst.
- Scheitert ein Alarm-Kanal (z. B. Teams nicht erreichbar), versucht MailRouter es nach 15 Minuten erneut. Die anderen Kanäle laufen trotzdem.

#### Viele Systeme in einer Regel

Bekommst du Backup-Mails von vielen Kundensystemen, brauchst du nicht für jedes System eine eigene Regel. Lege **eine** Regel im Modus **Detailed** an (Schritt *Condition*) und darin **eine Teilregel pro System** – meist unterscheidet sie der Absender. Verknüpfe die Teilregeln mit **OR**.

Gib jeder Teilregel ein **Label** (Schritt 2), z. B. *ACME – file server*. Ist der Wächter eingeschaltet, wird jedes Label **einzeln** überwacht: eigener Alarm, eigene Wiederholung, eigenes „back again“. In den Texten steht das Label für `{match_label}`, z. B. Betreff `Backup fehlt: {match_label}`. Ohne eigenen Text schreibt MailRouter Regelname und Label in den Betreff.

Zusätzlich hat jede Teilregel bei eingeschaltetem Wächter das Feld **Watch: own hours**: eigene Stunden für dieses System, z. B. 170 für ein System, das nur einmal pro Woche sichert. Leer = **Alert after** der Regel.

![Teilregeln mit Label als Überschrift – die erste aufgeklappt](img/32-waechter-teilregeln.jpg)

Teilregeln ohne Label werden nicht einzeln überwacht. Hat keine Teilregel ein Label, überwacht der Wächter die Regel als Ganzes. Schickt ein Kunde von zwei Adressen, gib beiden Teilregeln **dasselbe** Label: Sie zählen dann zusammen (gleiche eigene Stunden vorausgesetzt). Änderst du ein Label, beginnt der Wächter für dieses System neu und wartet auf die erste Mail.

> **Tipp:** Die Suche der Regelliste findet auch die Labels. Tippst du *ACME*, siehst du sofort die Regel mit dem ACME-System.

Regeln im Alarm siehst du rot in der Regelliste und auf dem Dashboard. Bei einer Regel mit Labels nennt die Liste die Systeme ohne Mail, das Dashboard zeigt jedes System in einer eigenen Zeile:

![Regelliste mit Wächter: ein Kundensystem ohne Mail, letzte Mail vor 7 Stunden, wartet auf die erste Mail](img/30-waechter-liste.jpg)

### Schritt 6: Advanced

Zusätzliche Parameter als JSON (**Extra JSON**), z. B. eine Kopie an eine weitere Adresse: `{"cc": ["chef@firma.de"]}`. Meist bleibt das Feld leer. Einen Suchausdruck, einen eigenen Executor-Befehl oder einen Absender (`from`) außerhalb deiner Postfächer dürfen hier nur Administratoren eintragen.

### Schritt 7: History

Hier siehst du jede Änderung an dieser Regel. Zeigst du auf ein geändertes Feld, siehst du *alt → neu*.

Speichere die Regel zum Schluss mit **Save**. Sie gilt ab dem nächsten Lauf. Fehlt ein Pflichtfeld, springt das Formular in den passenden Schritt.

## Regeln testen

**Bevor eine Regel scharf geschaltet wird, teste sie.** Dafür gibt es zwei Wege. Beide verändern nichts.

**Test a sample mail** (Menü **⋯** der Regelliste): Du gibst Absender, Betreff, Postfach und Text einer ausgedachten Mail ein und klickst auf **Test**. MailRouter zeigt, welche Regel greifen würde und was sie täte. Geprüft werden die gespeicherten, aktiven Regeln – speichere also vorher.

![Testmail: die Regel „Supplier invoices“ würde greifen](img/08-testmail.jpg)

**▶ Simulate** (oben in der Regelliste): Du wählst ein Postfach und die Zahl der neuesten Mails und klickst auf **▶ Simulate**. MailRouter liest diese echten Mails samt Text und Anhangsnamen und zeigt für jede, welche Regel greifen würde und was dann passiert. Es wird nichts verschoben, markiert oder verschickt.

![Simulation: welche Regel bei den neuesten Mails greifen würde](img/22-simulation.jpg)

## Änderungen zurückholen

**Rules → ⋯ → History** zeigt alle Änderungen an den Regeln deiner Postfächer, mit Benutzer und Zeit. Du kannst nach Art der Änderung (*created*, *changed*, *deleted*) und nach Benutzer filtern.

- **↺ Restore** holt eine alte Fassung zurück – auch eine gelöschte Regel. Das dürfen Administratoren und Power user.
- Die Änderungen einer einzelnen Regel siehst du auch im Schritt **History** des Regelformulars.

![Alle Änderungen an den Regeln, mit Restore](img/21-historie.jpg)

## Regeln exportieren und importieren

- **Export (JSON)** speichert die Regeln der Postfächer, die unter **Mailboxes ▾** gewählt sind, als Datei.
- **Import …** liest eine solche Datei ein. Du wählst, in welches Postfach Regeln ohne Postfach kommen, und ob die Regeln **hinzugefügt** werden (*Add to the existing rules*) oder die bestehenden **ersetzen** (*Replace all existing rules*, eine Sicherung bleibt erhalten).
- Power user können nur in ihre eigenen Postfächer importieren. Regeln für andere Postfächer in der Datei werden übersprungen und gemeldet.

## Verarbeitete Mails

Unter **Mail-Rules → Processed mails** steht jede Mail, die MailRouter bearbeitet hat, die neueste zuerst. Oben suchst du nach Betreff, Absender, Regel oder Fehlertext und filterst nach Zustand und Postfach.

![Liste der verarbeiteten Mails](img/09-verarbeitete-mails.jpg)

| Zustand | Bedeutung |
|---|---|
| **Done** | Regel hat gegriffen, Mail wurde verschoben |
| **Deleted** | Regel hat die Mail gelöscht |
| **No rule** | keine Regel passte, Mail bleibt im Posteingang |
| **Error** | eine Aktion ist gescheitert, Mail liegt im Fehlerordner |
| **Move pending** / **Error, move pending** | Aktionen sind gelaufen, das Verschieben steht noch aus |
| **Could not be read** | die Mail konnte nicht gelesen werden |
| **Ignored – sent by MailRouter** | Mail stammt von MailRouter selbst und wird nicht verarbeitet |

- **Open ↗** öffnet die Mail in Outlook im Web, dort wo sie jetzt liegt.
- **Text** zeigt den Text der Mail genau so, wie die Regeln ihn sehen. Outlook liefert MailRouter eine Textfassung der Mail, keinen HTML-Code. Hat die Regel einen Suchausdruck, steht darüber, welche Werte er in diesem Text findet – oder **no match**, wenn er nichts findet. Tabulatoren sind als ⇥ markiert, Zeilenenden als ␍. Mit **Copy** übernimmst du den Text und probierst deinen Suchausdruck daran mit **Test** aus. Das dürfen Administratoren und Power user.
- **⟳ Process again** schiebt eine Mail (Fehler, ohne Regel oder in *Gelöschte Elemente*) zurück in den Posteingang. Beim nächsten Lauf wird sie neu verarbeitet. Das ist sinnvoll, nachdem du die Ursache behoben oder eine passende Regel angelegt hast. Das dürfen Administratoren und Power user.

## Inbox check

Unter **Mail-Rules → Inbox check** siehst du die Mails, die **gerade im Posteingang liegen**, und wie MailRouter jede davon sieht. Hier suchst du, wenn du fragst: „Warum wurde diese Mail nicht verarbeitet?“ Oben wählst du Postfach und Anzahl der Mails und klickst auf **⟳ Refresh**.

![Inbox check mit den Schnellfiltern oben](img/10-inbox-check.jpg)

| Anzeige | Bedeutung |
|---|---|
| **Done** | bereits verarbeitet |
| **No rule** | geprüft, aber keine Regel passt. Leg eine an oder erweitere eine bestehende. |
| **would match: …** | eine Regel passt inzwischen, die Mail kam aber vor der Regel an (geprüft werden nur Absender, Betreff und Register, nicht der Text) |
| **Not processed yet** | kommt beim nächsten Lauf dran |
| **Ignored – received before start date** | älter als der Start von MailRouter. Ein Administrator kann sie mit **Reprocess inbox** nachholen. |
| **Waiting for full scan** | wird gerade durch **Reprocess inbox** neu geprüft |

Die Schilder über der Liste (z. B. *Focused · No rule 2*) filtern mit einem Klick, ein zweiter Klick zeigt wieder alle. Das **i** am Zeilenende zeigt Details zum Absender.

## Protokoll (Logs)

Unter **App-Settings → Logs** siehst du das Protokoll in Echtzeit (**auto refresh**). Administratoren sehen alles, alle anderen die Einträge ihrer Postfächer. **Download log file** speichert das Protokoll als Datei.

![Das Protokoll mit Filtern](img/23-logs.jpg)

## Regex library

Unter **Mail-Rules → Regex library** pflegen Administratoren Suchausdrücke mit Namen und Beschreibung. Alle anderen wählen sie im Regelformular nur aus. Ändert ein Administrator einen Ausdruck, gilt das für alle Regeln, die ihn nutzen.

## Aufräumen (Clean-up)

Unter **Mail-Rules → Clean-up** (nur Administratoren) legst du pro Postfach fest, aus welchen Ordnern alte Mails gelöscht werden, z. B. *Inbox/Done/Monitoring* nach 30 Tagen. **+ Add folder** legt einen Eintrag an.

![Ordner-Aufräumen mit Uhrzeit und Ordnern pro Postfach](img/18-aufraeumen.jpg)

- **Runs daily at:** Uhrzeit des täglichen Laufs.
- **Older than:** Alter in Tagen, gezählt ab Empfang.
- **How:** *Deleted Items* (wiederherstellbar) oder *permanently* (endgültig).
- **active:** Nur aktive Einträge laufen täglich mit.
- **Preview** (Auge) zählt nur, was gelöscht würde. **Run now** (Dreieck in der Zeile) oder **🗑 Run clean-up now** löscht sofort.

> **Wichtig – neue Einträge sind abgeschaltet:** Bei einem neuen Clean-up-Eintrag ist **active** aus Sicherheitsgründen **nicht** angehakt. Er löscht also noch nichts. Prüfe ihn erst mit **Preview** und schalte ihn dann ein (Haken **active** im Formular oder **Enable** in der Liste).

> **Vorsicht:** *permanently* gelöschte Mails sind weg.

## Doppelte Mails wegräumen (Deduplicate)

Manche Absender schicken dieselbe Meldung immer wieder, z. B. „Backup job 4711 failed at 03:12“, eine halbe Stunde später „Backup job 4712 failed at 03:41“. Unter **Mail-Rules → Deduplicate** sorgst du dafür, dass von solchen Meldungen nur die neueste im Ordner bleibt. Die älteren verschiebt MailRouter in einen anderen Ordner, z. B. *Inbox/Duplicates*.

- Es wird **nichts gelöscht**, nur verschoben.
- Gelesen oder ungelesen bleibt, wie es ist. Beide werden gleich behandelt.

![Deduplicate: Einträge pro Postfach mit letztem Ergebnis](img/25-deduplizieren.jpg)

### Wann sind Mails „gleich“?

MailRouter vergleicht nur Mails **vom selben Absender**. Vor dem Vergleich blendet es alles aus, was sich bei jeder Meldung ändert:

- Datum, Uhrzeit, Zahlen und Nummern
- IDs, Links und Mailadressen
- zitierte ältere Mails

Übrig bleibt das „Muster“ der Meldung, z. B. *backup job # failed at #*. Daraus berechnet MailRouter eine **Ähnlichkeit in Prozent**. Der Betreff zählt 40 %, der Text 60 %. Erreicht eine Mail den eingestellten Wert, kommt sie in die Gruppe der ähnlichsten neueren Mail.

> **Gut zu wissen:** Meldungen, die sich nur in einem Wort unterscheiden („Server **A** down“ und „Server **B** down“), haben etwa 50–60 % Ähnlichkeit. Mit **90 %** bleiben sie getrennt, mit einem niedrigen Wert landen sie in einer Gruppe. Fang mit 90 % an und probier andere Werte in der **Preview** aus.

### Einen Eintrag anlegen

**+ Add folder** oder **+ Folder for this mailbox** öffnet das Formular.

![Formular eines Deduplicate-Eintrags](img/26-dedup-formular.jpg)

| Feld | Bedeutung |
|---|---|
| **Mailbox** / **Folder to check** | Postfach und Ordner, der aufgeräumt wird, meist *Inbox* |
| **Move duplicates to** | Zielordner für die älteren Mails. Wählst du einen anderen **Folder to check**, stellt MailRouter hier automatisch *dieser Ordner/Duplicates* ein. Du kannst ihn danach noch ändern. Fehlt der Ordner, legt MailRouter ihn an. |
| **Similarity at least** | ab wie viel Prozent Mails als gleich gelten (50–100 %, Vorschlag 90 %) |
| **Keep the newest** | wie viele der neuesten Mails jeder Gruppe im Ordner bleiben |
| **Look at the last** | nur Mails der letzten *N* Tage werden verglichen |
| **Run every** | alle wie viele Minuten der Eintrag läuft |
| **include all subfolders** | Jeder Ordner unterhalb des geprüften Ordners wird ebenfalls aufgeräumt, jeder für sich: Mails aus verschiedenen Ordnern werden nie miteinander verglichen. Die Duplikate aus allen Ordnern landen im Ordner unter **Move duplicates to**. Dieser Ordner selbst und alles darunter wird nie geprüft, auch wenn er unterhalb des geprüften Ordners liegt. |
| **active** | Haken gesetzt = läuft automatisch. Bei einem neuen Eintrag ist der Haken **nicht** gesetzt (siehe unten). |

> **Wichtig – neue Einträge sind abgeschaltet:** Bei einem neuen Deduplicate-Eintrag ist **active** aus Sicherheitsgründen **nicht** angehakt. Er verschiebt also noch nichts. Schau dir erst die **Preview** an und schalte ihn dann ein (Haken **active** im Formular oder **Enable** in der Liste).

**Vorgaben für neue Einträge** (nur Administratoren): Unter **Settings → Processing → Deduplicate – defaults for new entries** stellst du ein, womit neue Einträge starten:
- den Namen des Unterordners für die Duplikate, z. B. *Doppelte* statt *Duplicates*
- die Ähnlichkeit
- die Anzahl der Tage
- wie viele Mails jeder Gruppe bleiben

Vorhandene Einträge behalten ihre Werte. **Reset to built-in values** stellt die eingebauten Werte wieder her.

![Vorgaben für neue Deduplicate-Einträge in den Einstellungen](img/28-dedup-vorgaben.jpg)

### Erst ansehen, dann laufen lassen

**Preview** in der Zeile zeigt die gefundenen Gruppen. Bei jeder Mail steht, ob sie bleibt (**stays**) oder verschoben würde, und wie ähnlich sie ist. Dabei wird nichts verschoben.

![Preview mit Probe-Wert: welche Mail bleibt, welche verschoben würde](img/27-dedup-vorschau.jpg)

- Bei **Try similarity** gibst du einen anderen Wert ein und klickst **Show**. Das wird nicht gespeichert.
- Passt das Ergebnis, übernimmt **Use … % for this entry** den Wert.
- **Run now** (Dreieck am Zeilenende) verschiebt sofort einmal. Das Ergebnis steht danach unter **Last result** und in **Recent runs**.

### Automatisch

- Jeder aktive Eintrag läuft in seinem eigenen Abstand (**Run every**), immer direkt nach einem Durchlauf der Regeln. So sehen deine Regeln neue Mails zuerst.
- Mails, die MailRouter noch fertig bearbeiten muss, lässt der Deduplizierer in Ruhe.
- Ein neuer Eintrag wartet zuerst einen Abstand lang. In der Zeit kannst du die **Preview** prüfen.
- **Pause** auf dem Dashboard hält auch den Deduplizierer an. **Run now** geht trotzdem.
- Pro Eintrag und Lauf werden höchstens die neuesten 2000 Mails verglichen.

**Wer darf was?**

- **Administrator:** alles.
- **Power user:** Einträge für die eigenen Postfächer anlegen, ändern, laufen lassen und löschen.
- **Read-only:** die Einträge der eigenen Postfächer und ihre **Preview** ansehen.

# Mail-Reminder

## So funktionieren Reminder

Ein Reminder erinnert an eine Aufgabe mit Fälligkeitsdatum, z. B. „Zertifikat mail.example.com erneuern bis 01.03.2027“.

1. Ab einem Startzeitpunkt (z. B. 30 Tage vorher) schickt MailRouter Erinnerungsmails an die Empfänger.
2. Je näher das Datum rückt, desto öfter kommt eine Mail (z. B. erst wöchentlich, in der letzten Woche täglich).
3. Ist die Aufgabe erledigt, klickt jemand auf **✓ Done**. Das neue Fälligkeitsdatum ist dann *heute + normales Intervall* (z. B. 365 Tage), und der Kreislauf beginnt von vorn.
4. Bleibt die Aufgabe liegen, kann MailRouter nach einigen Tagen zusätzlich an eine Eskalationsstelle schreiben, z. B. an die Teamleitung.

Absender ist immer das Postfach des Reminders. Der Text kommt aus einer **Vorlage** (Template). Ist die Verarbeitung pausiert, gehen keine Reminder raus.

## Die Reminder-Liste

Unter **Mail-Reminders → Reminders** siehst du alle Reminder, gruppiert nach Postfach.

![Die Reminder-Liste](img/11-reminder-liste.jpg)

| Spalte | Inhalt |
|---|---|
| **Due** | Fälligkeitsdatum und Restzeit, z. B. „noch 76 Tage“ |
| **Interval** | normales Intervall und ab wann Mails kommen |
| **Recipients** | wer die Mails bekommt |
| **Next mail / Last mail** | nächster und letzter Versand |

**Filter:** Suche (Name, Kunde, Empfänger, Text, Datum), Zustand (*overdue*, *due within 7 days*, *reminders running*, *not yet started*, *with errors*, *needs a template* …), Kunde und **Mailboxes ▾**.

**Knöpfe:**

| Knopf | Wirkung |
|---|---|
| **✓ Done** | Aufgabe erledigt, neues Fälligkeitsdatum = heute + Intervall |
| **✉ Send now** | Erinnerungsmail sofort an alle Empfänger schicken, ohne auf den Plan zu warten |
| **Disable** / **Enable** | Reminder ab- oder einschalten. Abgeschaltete Reminder schicken keine Mails. |
| **✕** | Reminder löschen |
| **📅 Calendar (.ics)** | Kalenderdatei mit den Fälligkeiten der **gerade angezeigten** Reminder. Öffne sie in Outlook. |
| **Import …** | viele Reminder auf einmal einlesen (siehe *Reminder importieren*) |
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

### Reminder

- **Name:** z. B. „SSL-Zertifikat erneuern“. Er dient als Betreff, wenn die Vorlage keinen eigenen hat.
- **Mailbox (sender):** von diesem Postfach geht die Mail raus.
- **Customer:** aus der Kundenliste wählen oder einen beliebigen Namen eintippen. Optional.
- **active (mails are sent):** nur aktive Reminder schicken Mails.

### Due date

![Schritt Due date](img/12-reminder-faelligkeit.jpg)

- **Due date:** wann die Aufgabe das nächste Mal fällig ist.
- **Normal interval:** wie oft die Aufgabe normalerweise anfällt, in Tagen (365 = jährlich). Verschiebst du das Fälligkeitsdatum, bleibt das Intervall gleich.
- **Send time:** Uhrzeit, zu der die Mails an einem Versandtag rausgehen.

Unter den Feldern steht, wann die erste Erinnerung kommt.

### Message

![Schritt Message mit Vorlage, Anweisungen und Empfängern](img/13-reminder-nachricht.jpg)

- **Template:** die Vorlage für Betreff, Text und Textformat. Sie ist Pflicht.
- **Instructions:** was nur für diesen Reminder gilt, z. B. wo das Zertifikat erneuert wird. Der Text erscheint in der Mail an der Stelle `{instructions}` der Vorlage. Fehlt `{instructions}` in der Vorlage, weist das Formular darauf hin. Bleibt das Feld leer, gelten die Standard-Anweisungen aus den Einstellungen (falls vorhanden).
- **👁 Preview** zeigt die Mail so, wie sie heute verschickt würde.
- **Recipients:** Hake die Empfänger an. Jeder bekommt eine eigene Mail. Die Liste pflegen Administratoren unter **Mail recipients**.

### Sending

![Schritt Sending: ab 30 Tagen wöchentlich, ab 7 Tagen täglich](img/14-reminder-versand.jpg)

- **Start sending:** wie viele Tage vor der Fälligkeit die erste Mail kommt.
- Darunter bis zu fünf Zeilen: *ab X Tagen vorher alle Y Tage*. Jede Zeile braucht weniger Tage als die darüber. Leere Zeilen zählen nicht.
- Vom Start bis zur ersten Zeile gilt das Intervall der ersten Zeile, nach der Fälligkeit das der letzten – bis jemand **Done** klickt.
- Pro Reminder geht höchstens eine Mail pro Tag raus. Scheitert eine Mail, versucht MailRouter es am nächsten Tag noch einmal.

### Escalation

**Escalate N days after the due date** und Empfänger: Ist der Reminder N Tage nach Fälligkeit noch offen, bekommen diese Empfänger jede weitere Erinnerung mit. Der Betreff beginnt dann mit „⚠ Eskalation:“. 0 schaltet die Eskalation ab.

### Done notification

![Schritt Done notification mit Betreff, Text und Platzhaltern](img/15-reminder-erledigt-info.jpg)

Hake Empfänger an, die erfahren sollen, dass die Aufgabe erledigt ist. Sie bekommen eine Mail vom Postfach des Reminders. Betreff und Text kannst du frei ändern. Lässt du sie leer, gilt der eingebaute Text. Ohne Empfänger wird keine Mail verschickt.

### Done und History

- **Done** markiert die Aufgabe als erledigt und zeigt, wann und von wem sie zuletzt erledigt wurde.
- **History** listet, was mit dem Reminder passiert ist: gesendete und gescheiterte Mails, Eskalationen, **Done**, Benachrichtigungen und Änderungen.

Speichere den Reminder mit **Save**. In der Leiste unten stehen außerdem **✉ Send now** (verschickt den gespeicherten Stand) und **✓ Done**.

## Platzhalter in Remindern

Ein Klick auf einen Platzhalter unter dem Textfeld fügt ihn ein. Zeigst du darauf, siehst du die Erklärung.

| Platzhalter | wird ersetzt durch |
|---|---|
| `{name}` | Name des Reminders |
| `{customer}` | Kunde |
| `{username}` | Anzeigename des Empfängers |
| `{target}` | Fälligkeitsdatum |
| `{days}` / `{status}` | Resttage als Zahl / als Text („noch 5 Tage“, „heute fällig“, „seit 2 Tagen überfällig“) |
| `{span}` | normales Intervall in Tagen |
| `{mailbox}` | Postfach (Absender) |
| `{instructions}` | Anweisungen des Reminders |
| `{link}` | Link zum Reminder in MailRouter, mit **Done**-Knopf |
| `{appinstance}` | Name dieser MailRouter-Installation |
| `{applogo}` | Logo als Bild (nur bei Markdown-Vorlagen) |
| `{customer_firstname}`, `{customer_lastname}`, `{customer_position}`, `{customer_phone}`, `{customer_mobile}`, `{customer_email}` | Ansprechpartner des Kunden aus der Kundenliste |
| `{done_by}`, `{done_at}`, `{old_target}`, `{old_status}` | nur in der Done-Benachrichtigung: wer, wann, altes Datum, Stand beim Erledigen |

Im **Betreff** sind nur `{name}`, `{customer}`, `{days}`, `{target}`, `{status}` und `{appinstance}` erlaubt (in der Done-Benachrichtigung zusätzlich `{done_by}`, `{done_at}`, `{old_target}`, `{old_status}` und `{span}`). Mit `{customer:30}` begrenzt du einen Platzhalter auf 30 Zeichen.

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
- Klammern lassen sich verschachteln.
- Das funktioniert überall, wo es Platzhalter gibt: in Vorlagen, Anweisungen, Betreffs, in der Done-Benachrichtigung und in den Aktionen der Regeln.
- Klammern ohne Platzhalter darin bleiben unverändert stehen.
- Prüfe das Ergebnis mit **👁 Preview**. In der Vorschau einer Vorlage sind alle Kontaktfelder mit Beispielwerten gefüllt.

## Reminder importieren

**Import …** in der Reminder-Liste liest viele Reminder auf einmal aus einer CSV- oder Excel-Datei ein, ein Reminder pro Zeile. **Download a sample file** im Dialog liefert eine Beispieldatei.

- Spalten: `mailbox`, `name`, `customer`, `due` (TT.MM.JJJJ), `span` (Tage), `send time`, `recipients`, optional `start`, `template` (Name) und `instructions`. Deutsche Spaltennamen gehen auch.
- Die Empfänger müssen in der Liste **Mail recipients** stehen und für dich freigegeben sein.
- Ohne `mailbox` kommen die Reminder in dein Postfach, wenn du genau eines hast. Ohne `template` gilt die Standardvorlage, der Versandplan ist der Standard aus den Einstellungen.
- Zeilen mit Fehlern werden übersprungen und aufgelistet, die übrigen werden importiert.

## Vorlagen (Templates)

Unter **Mail-Reminders → Templates** (Administratoren und Power user) pflegst du die Vorlagen. Ändere die Vorlage, und die nächste Mail aller Reminder mit dieser Vorlage ändert sich mit. Unten im Formular stehen die Reminder, die die Vorlage nutzen.

![Eine Vorlage bearbeiten](img/16-vorlage.jpg)

- **Subject:** Betreff mit Platzhaltern. Leer = Name des Reminders mit Resttagen.
- **Text format:** *Plain text* oder *Markdown*. Markdown wird als formatierte HTML-Mail verschickt (`**fett**`, Listen, Links, Tabellen).
- **👁 Preview** zeigt die Mail mit Beispielwerten.
- **Who may use it:** *only me*, *me and chosen users* oder *all users*. Andere können eine geteilte Vorlage nutzen und mit **Duplicate** kopieren, aber nicht ändern. Ändern und löschen dürfen nur die Besitzerin oder der Besitzer und Administratoren.
- Eine Vorlage, die noch von einem Reminder genutzt wird, lässt sich nicht löschen.

## Kunden (Customers)

Unter **Mail-Reminders → Customers** (nur Administratoren) pflegst du die Kundenliste mit Ansprechpartner. Die Kontaktdaten stehen in Remindern als Platzhalter zur Verfügung.

![Einen Kunden mit Ansprechpartner bearbeiten](img/17-kunde.jpg)

- **Name** und **Note** (z. B. Kundennummer),
- **Contact person:** Name, Vorname, Position, Telefon, Handy, Mailadresse,
- **Who may pick it:** welche Benutzer den Kunden im Reminder auswählen dürfen. Andere sehen weder den Kunden noch seinen Ansprechpartner.

In der Kundenliste zeigt eine Zahl, wie viele Reminder es zu dem Kunden gibt. Ein Klick darauf öffnet die Reminder-Liste, gefiltert auf diesen Kunden.

## Mail-Empfänger (Mail recipients)

Unter **Mail-Reminders → Mail recipients** (nur Administratoren) steht die Liste der Adressen, an die Reminder gehen dürfen: **E-mail address**, **Display name** (für `{username}`), **active** und **Who may use it**. Eine geänderte Adresse gilt sofort für alle Reminder. Inaktive Empfänger bekommen keine Mails.

## Deine Reminder als Empfänger

Meldest du dich mit deiner Mailadresse an (z. B. über **Sign in with Microsoft**), siehst du alle Reminder, bei denen du Empfänger oder Eskalations-Empfänger bist, auch ohne Zugriff auf das Postfach. Sie sind mit *read-only* markiert.

![Ansicht für Empfänger: nur lesen und Done](img/20-empfaenger.jpg)

- Du kannst jeden dieser Reminder öffnen und lesen, aber nicht ändern.
- Ist die Aufgabe erledigt, klicke auf **✓ Done**.
- Der Link `{link}` in der Erinnerungsmail führt dich direkt zum Reminder.
- **📅 Calendar (.ics)** enthält auch diese Reminder.

# Für Administratoren

## Dashboard

Das **Dashboard** ist die Startseite für Administratoren. Es zeigt auf einen Blick, ob alles läuft:

- die Statuszeile mit Dienst, nächstem Lauf und den aktiven Postfächern,
- Kacheln **Processed**, **Errors** und **No matching rule** (letzte 24 Stunden, mit Vergleich der letzten 7 Tage zu den 7 Tagen davor),
- überfällige und bald fällige Reminder,
- **Watch:** Regeln, deren Wächter zu lange keine Mail gesehen hat (erscheint nur, wenn mindestens eine Regel einen Wächter hat),
- Treffer pro Regel, Problemregeln, Regeln ohne Treffer und Mails ohne Regel nach Absender. Mit **+ Rule** legst du direkt eine Regel für diesen Absender an,
- Zustand von System, Microsoft Graph, Executors und Message Router.

![Dashboard-Kachel Watch mit einem Kundensystem im Alarm](img/31-waechter-dashboard.jpg)

**Überwachung mit PRTG:** Der Sensor hat zwei zusätzliche Kanäle. **Time since last mail** zeigt, wie viele Sekunden seit der letzten verarbeiteten Mail vergangen sind – egal in welchem Postfach und ob eine Regel passte. So merkst du, wenn gar keine Mails mehr ankommen. **Watch alarms** zählt die Regeln und Kundensysteme (Labels der Teilregeln) im Alarm. Beide Kanäle haben keine Grenzwerte und verändern **Health** nicht: Eine fehlende Backup-Mail ist ein Problem der Sicherung, nicht von MailRouter. Grenzwerte setzt du bei Bedarf selbst in PRTG.

**Knöpfe oben rechts:**

| Knopf | Wirkung |
|---|---|
| **Run now** | startet sofort einen Lauf, statt auf den nächsten zu warten. Nach dem Start von MailRouter kommt der erste Lauf erst nach einem Intervall – Zeit, um notfalls eine Regel abzuschalten. |
| **Pause** / **Resume** | hält die Verarbeitung an – auch Reminder, Aufräumen und Deduplicate – bzw. setzt sie fort |
| **⋯ → Dry run** | liest die Postfächer und zeigt, was passieren würde. Es wird nichts verändert. |
| **⋯ → ↻ Reload folders** | liest die Ordner neu ein, z. B. nachdem du in Outlook einen Ordner angelegt hast |
| **⋯ → ⟳ Reprocess inbox …** | prüft alle Mails, die im Posteingang liegen, noch einmal gegen die Regeln – auch ältere – und führt die Aktionen aus. Große Ordner laufen über mehrere Durchgänge; **Stop full scan** bricht ab. |

## Einstellungen

Unter **App-Settings** finden Administratoren die Verwaltung:

![Einstellungen mit dem Abschnittsmenü links](img/19-einstellungen.jpg)

| Seite | Inhalt |
|---|---|
| **Settings** | Abschnitte *General* (Name, Logo, Verbindung, Postfächer), *Processing*, *Notifications*, *Default texts*, *Reminder defaults*, *Monitoring*, *Message Router*, *Backup* |
| **Logs** | Protokoll in Echtzeit, mit Filter und Download |
| **Users** | Benutzer anlegen, Rolle und Postfächer zuweisen |
| **Access** | aus welchen Netzen MailRouter erreichbar ist |
| **Executors** | Windows- oder Linux-Rechner, auf denen Regeln Befehle ausführen |

### Standardtexte der Aktionen

Unter **Settings → Default texts** legen Administratoren Betreff und Text fest, die MailRouter in eine Regel einträgt, sobald dort eine Aktion eingeschaltet wird: für **send_mail**, **forward**, **reply**, **teams**, **webhook**, **executor** und **messagerouter** sowie für die Alarme des Wächters (*Watch – alert* und *Watch – back again*). Alle Platzhalter sind erlaubt, z. B. `Backup OK: {match_label}`.

![Standardtexte der Aktionen in den Einstellungen](img/33-standardtexte.jpg)

- Vorhandene Regeln behalten ihre eigenen Texte. Ein geänderter Standardtext gilt für Felder, die du ab jetzt füllst.
- Lässt du in einer Regel ein Feld leer, nimmt MailRouter beim Senden den Standardtext – bei Teams, beim Text von **send_mail**, beim Titel des Message Routers und beim Wächter. Die übrigen Texte (z. B. beim Weiterleiten) bleiben dann leer.
- Eine geänderte Vorgabe zeigt darunter den eingebauten Text. **Reset to built-in texts** stellt alle eingebauten Texte wieder her.

Unter **Settings → Reminder defaults** legen Administratoren fest, mit welcher Vorlage, welchen Standard-Anweisungen und welchem Versandplan neue Reminder starten, sowie den Wortlaut der Resttage und das Datumsformat von `{target}`.

# Häufige Fragen

**Eine Mail wurde nicht verarbeitet. Was tun?**
Öffne **Inbox check** und suche die Mail. Dort steht der Grund. Meist ist es *No rule* (keine Regel passt) oder *received before start date*.

**Eine Mail liegt im Fehlerordner.**
Suche sie unter **Processed mails**. In der Zeile steht die Fehlermeldung. Behebe die Ursache und klicke auf **⟳ Process again**.

**Die falsche Regel greift.**
Teste mit **Test a sample mail** oder **▶ Simulate**. Greift eine allgemeinere Regel zuerst, gib der speziellen Regel eine niedrigere Nummer.

**Ein neuer Outlook-Ordner fehlt in der Auswahl.**
Klicke auf **↻ Reload folders**. Oder wähle im Regelformular **+ New folder …**, den übergeordneten Ordner und den Namen.

**Deduplicate hat zwei verschiedene Meldungen zusammengefasst.**
Erhöhe **Similarity at least**, z. B. auf 90 oder 95 %. Prüfe den Wert vorher mit **Preview** und **Try similarity**. Die verschobenen Mails findest du im Zielordner, z. B. *Inbox/Duplicates*. Von dort ziehst du sie in Outlook zurück.

**Deduplicate verschiebt nichts, obwohl es doppelte Mails gibt.**
Liegen die Mails außerhalb des Zeitfensters (**Look at the last**)? Kommen sie von verschiedenen Absendern? Ist der Eintrag aktiv? Ein neuer Eintrag läuft erst nach einem Abstand automatisch. Mit **▶ Run now** startest du ihn sofort.

**Der Wächter meldet Alarm, obwohl die Backup-Mail kam.**
Prüfe mit **▶ Simulate**, welche Regel die Mail bekommt. Nimmt eine Regel mit niedrigerer Nummer sie vorher weg, sieht der Wächter sie nicht. Gib der Wächter-Regel eine niedrigere Nummer.

**Ich habe eine Regel versehentlich geändert oder gelöscht.**
**Rules → ⋯ → History**, die alte Fassung suchen, **↺ Restore**.

**Beim Speichern meldet MailRouter ein Problem mit meinem Suchmuster.**
Muster mit verschachtelten Wiederholungen wie `(a+)+` sind nicht erlaubt. Vereinfache das Muster.

**Eine Regel hängt, MailRouter braucht 100 % CPU.**
Seit 4.17 bricht MailRouter jedes Suchmuster nach 2 Sekunden ab. Unter **Processed mails** steht dann bei der Mail *regular expression stopped …*. Prüfe das Muster mit **Test** und achte auf die Warnung **slow**. Nach einem Neustart wartet MailRouter außerdem erst ein volles Intervall, bevor es die Postfächer liest. In dieser Zeit kannst du eine Regel abschalten, die Probleme macht.

**Der Test im Suchausdruck findet die Werte, aber in den Aktionen bleiben `{regex-…}` leer.**
Der Test arbeitet mit deinem Beispieltext. MailRouter durchsucht aber die Textfassung, die Outlook liefert – sie kann anders aussehen als der HTML-Code oder eine kopierte Mail, z. B. stehen Bezeichnung und Wert in einer Zeile oder ein Feld fehlt. Klicke unter **Processed mails** bei der Mail auf **Text**: Du siehst den echten Text und welche Werte der Suchausdruck darin findet. Kopiere den Text mit **Copy** in den Test und passe das Muster an.

**Die Erinnerungsmail soll sofort raus.**
Im Reminder oder in der Reminder-Liste **✉ Send now** klicken.

**Ich habe einen Reminder erledigt, aber die Mails kommen weiter.**
Klicke im Reminder auf **✓ Done**. Erst dann springt das Fälligkeitsdatum weiter.

**Ich will die Fälligkeiten in meinem Kalender sehen.**
In der Reminder-Liste filtern, dann **📅 Calendar (.ics)** laden und die Datei in Outlook öffnen.

**Ich kann mich nicht mehr anmelden.**
Nach 30 Fehlversuchen in 10 Minuten ist der Benutzername kurz gesperrt. Warte etwa zehn Minuten. Hast du dein Passwort vergessen, wende dich an einen Administrator.

# Begriffe

| Oberfläche | Bedeutung |
|---|---|
| Rule | Regel |
| Mailbox | Postfach |
| Sender | Absender |
| Keywords | Suchwörter |
| Condition (Simple / Detailed) | Bedingung (einfach / mit Teilregeln) |
| Search regex | Suchausdruck, holt Werte aus der Mail |
| Regex library | Sammlung der Suchausdrücke |
| Action | Aktion |
| Limit | Höchstzahl einer Aktion pro Zeitraum |
| Target folder / Error folder | Zielordner / Fehlerordner |
| Hits | Treffer einer Regel |
| Watch / Alert | Wächter, meldet ausbleibende Mails / Alarm |
| Label (Teilregel) | Name einer Teilregel – Überschrift, `{match_label}`, einzeln überwacht vom Wächter |
| Back again | Entwarnung: es kam wieder eine Mail |
| Processed mails | verarbeitete Mails |
| Process again | erneut verarbeiten |
| Inbox check | Posteingangsprüfung |
| Focused / Other | Relevant / Sonstige (Outlook-Posteingang) |
| Simulate / Dry run | Probelauf ohne Änderungen |
| Reprocess inbox | Posteingang komplett neu prüfen |
| History / Restore | Änderungsverlauf / wiederherstellen |
| Clean-up | Aufräumen alter Mails |
| Reminder | Erinnerung |
| Due date | Fälligkeitsdatum |
| Normal interval | normales Intervall |
| Send time | Versanduhrzeit |
| Template | Vorlage |
| Instructions | Anweisungen |
| Placeholder | Platzhalter |
| Recipients | Empfänger |
| Escalation | Eskalation |
| Done | erledigt |
| Done notification | Benachrichtigung über die Erledigung |
| Customer / Contact person | Kunde / Ansprechpartner |
| Read-only | nur lesen |
| Power user | darf Regeln und Reminder seiner Postfächer bearbeiten |
