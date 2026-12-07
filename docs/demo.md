# CasePal demo: script for a legal and business audience

A 15-minute live demo plus questions, run on a laptop. The story is one employment-law client,
from the first message to the lawyer's report. All people, companies and documents are invented.

The case is created fresh for the day you present, so every deadline in it is current: the
Kündigung arrived 18 days ago and the deadline to sue (Klagefrist) ends within the week, so
CasePal flags it as urgent. The presenter's sheet (`.data/demo/HANDOUT.md`) has the exact dates,
the client's lines and what the report should find.

## Before the interview

**The day before**

1. `.env` has `CASEPAL_LLM_PROVIDER=azure` and the Azure OpenAI endpoint, deployment names and key
   (an EU region).
2. `scripts/demo.sh up`, then run the whole story once. The first start builds the images and
   loads the legal sources, so it takes a while; later starts are much quicker. Note how long each
   step takes, so you know which pauses are normal.
3. `scripts/demo.sh save-report`: keeps the rehearsal's report in `.data/demo/fallback/` (PDF and
   Word with real names, and the pseudonymised PDF). Open the PDF once so it is one click away.
4. Try the offline mode once: `scripts/demo.sh offline`, a few steps of the story, then
   `scripts/demo.sh online`. See [Safety net](#safety-net).

**30 minutes before**

1. `scripts/demo.sh case`: a fresh case and client link for today.
2. Open four browser tabs and sign in where needed:
   - **Staff panel** `http://localhost:3001/login`: paste the token from
     `.data/demo/lawyer-token.txt` and open the new case.
   - **Client link**: the `Client:` line printed by the script.
   - **Mailpit** `http://localhost:8025`: where the client's access code arrives.
   - **The handout**, `.data/demo/HANDOUT.md`, on a second screen or printed.
3. Put the five files from `.data/demo/documents/` in a folder you can reach from the upload dialog.
4. Turn off notifications. Zoom the browser to 125 %.

## The story in eight steps

Each step has what to **show** and what to **say**. The talking points are written for lawyers
and business people: talk about their risk and their time, not about the technology.

### 1. The problem (no screen, 1 minute)

**Say:**
- An employment-law firm takes a dismissal case. The client has three weeks to sue (§ 4 KSchG). If
  that deadline is missed, the dismissal stands, however wrong it was.
- Today intake means a 30 to 45-minute call, a client who forgets half the facts, and documents
  that arrive as blurred phone photos.
- AI could do much of this, but a firm cannot simply send client data to a language model:
  professional secrecy (§ 203 StGB) and the GDPR stand in the way.
- CasePal is built around one rule: **no real name, address or account number ever reaches the
  model.** The rest of the demo shows how this works and what the lawyer gets.

### 2. The lawyer opens the case (staff panel, 1 minute)

**Show:** the case in the staff panel, tab `Beteiligte & Links`.

**Say:**
- The lawyer enters the client and the employer once. CasePal stores the real names in a separate,
  encrypted vault; the rest of the system only ever sees placeholders such as `[PERSON_1]`.
- CasePal creates a personal link for the client, sent by e-mail or SMS. It expires, and it only
  works together with a code.

### 3. The client signs in (client tab and Mailpit, 1 minute)

**Show:** open the client link, `Zugangscode anfordern`, copy the code from Mailpit, `Weiter`.

**Say:**
- No account and no password for the client: a link plus a one-time code, like online banking.
- The client is told up front that the assistant gives no legal advice and that everything goes to
  their lawyer.

### 4. The interview (client tab, 3 minutes)

**Show:** paste the first message from the handout. Answer two or three follow-up questions from the
handout table. Answer one with `Weiß ich nicht`.

Then switch to the staff panel, tab `Übersicht`: the deadline warning is already there.

**Say:**
- The assistant asks what a lawyer would ask in a dismissal case: when the letter arrived, who
  signed it, whether there is a works council, how long the client has worked there. It follows a
  checklist the firm controls, not a free conversation.
- "I don't know" is a valid answer, and the gap is marked as a gap in the report. The assistant
  doesn't guess.
- **The deadline was calculated the moment the client gave the date of receipt: by fixed rules in
  code, never by the AI**, including weekends and public holidays (§ 193 BGB). The lawyer is warned
  before the interview is even finished.

### 5. The documents (client tab, 2 minutes)

**Show:** drag `01_Kuendigungsschreiben_Foto.jpg` (a phone photo) and the e-mail
`05_Email_Aufhebungsangebot_….pdf` together onto the drop area. Under "Ihre Unterlagen" they
appear as "Kündigungsschreiben" and "Angebot Aufhebungsvertrag", and the matching requested items
get a tick. Wait for "Der Assistent liest die Unterlage …". (All five files work too, but the
assistant reads them one after the other, which takes a few minutes.)

**Say:**
- Clients send what they have: photos and scans, several at once. CasePal reads them (text
  recognition), checks them against what the client said, and asks if something doesn't match.
- The names come from the content, by fixed rules, not from the file name: the browser doesn't
  even send the file name, because "Kuendigung_Mustermann.pdf" already contains a name.
- Before any text from a document goes to the model, the names, addresses, IBANs and personnel
  numbers in it are replaced, and the result is checked a second time. If that check is not
  certain, the text is held back for a human to look at instead of being sent. CasePal fails
  closed.

### 6. The client confirms (client tab, 1 minute)

**Show:** `Zusammenfassung prüfen`. Correct one point (for example the start date), tick the box,
`Bestätigen und absenden`.

**Say:**
- The client confirms the facts in their own words. A correction is marked as such: the lawyer can
  see what the client said and what they changed.
- This is the record the lawyer works from, and it is signed off by the client.

### 7. What the AI saw (staff panel, 2 minutes)

**Show:** tab `Sachverhalt`, then `Unterlagen`: download the redacted PDF of the letter. Then switch
on `Klarnamen anzeigen` and point at the banner. Finish in `Protokoll`.

**Say:**
- This is exactly what the model saw: a placeholder such as `[PERSON_3]` got the merged position,
  not "Kevin Becker".
  The legal reasoning works just as well with placeholders.
- Only the lawyer can switch to real names, and every look is recorded in the log, with who and
  when.
- **This is the answer to "may we use AI with client data at all?":** the model never receives it.

### 8. The report (staff panel, 3 minutes)

**Show:** tab `Bericht & Export`. Open the report: the deadline at the top, then the points of
law. Walk through two of them:
- **Betriebsrat:** the works council was informed three days before the letter was written. Its
  one-week period (§ 102 Abs. 2 BetrVG) had not run out, so the dismissal may be void.
- **Kündigungsfrist:** the letter says "zum" the end of next month, but after seven years the
  notice period is two months to the end of a month (§ 622 Abs. 2 Nr. 2 BGB).

Then the severance offer: it expires **before** the deadline to sue. Finally export as Word.

**Say:**
- The report is structured like a legal opinion (Obersatz, Voraussetzungen, Subsumtion,
  Ergebnis), with gaps, risks and open questions for each point.
- Every statute and decision it cites comes from public legal databases (Gesetze im Internet and
  the federal legal information portal). CasePal checks each citation against that database, and in the version
  in force on the relevant date. A citation the system cannot verify is flagged, not shown as fact.
- It is a draft for the lawyer, not advice to the client. The lawyer decides, and gets to that
  decision in minutes instead of hours.
- The export goes into the firm's document management system as Word or PDF.

## Closing (1 minute)

**Say:**
- The client does the intake once, on a phone, at any hour. The lawyer starts from a confirmed
  record and a draft assessment instead of a phone call. The deadline is flagged the moment it is
  known, not when someone gets round to the file.
- Data protection by design: pseudonymised before the model, real names only in an encrypted vault
  in the firm's EU cloud, every access logged.
- The firm controls the checklists and the rules; the AI does the reading, sorting and drafting.

## Questions you may get

**"What if the AI is wrong?"** It drafts, the lawyer decides. Deadlines and citation checks are not
done by the AI at all; they are code that is tested. Where the AI is unsure, the report says so
(`Lücken`, `Offene Fragen`).

**"Does client data go to OpenAI or the US?"** The model runs in Microsoft Azure in an EU region,
and even there it only receives placeholders. The real names never leave the firm's vault.

**"How do you know nothing leaks?"** A dedicated leak test suite plants synthetic names,
addresses and account numbers in chat messages, documents and the analysis, runs every path that
leads to the model, and fails the build if a single planted value arrives there. It runs on every
change.

**"Can it do other areas of law?"** The interview checklist and the points of law are
configuration, not code. Dismissal is the first; the next area is a new checklist and a new set of
points of law.

**"What does it cost to run?"** Mostly the model calls, which grow with the length of the
interview and the documents. Look at the token usage of the rehearsal case in the Azure portal
before the interview, so you have a real figure.

**"Is it in production?"** It's a working system, built and tested like production software, with
the Azure setup written as code and no passwords in it. It hasn't been used with real clients.

## Safety net

Three levels, from least to most disruptive:

1. **Slow model:** keep talking; the answer streams in. For step 8, the saved report
   (`.data/demo/fallback/bericht.pdf`) can stand in for the live one.
2. **No model at all** (network or Azure down): `scripts/demo.sh offline`. In about a minute the
   stack runs with a scripted model and a fresh case; continue from step 3 with the new client
   link. Everything except the wording is live: pseudonymisation, the vault, the deadline in code,
   the citation check against the legal sources, the log and the exports.
   - **Say it:** "I'm switching to offline mode. The assistant's wording is prepared, everything
     else runs live." Each assessment in the report also says "Demo-Modus", so nothing is passed
     off as the model's work.
   - **Answer in order:** the scripted assistant asks the handout's questions in the handout's
     order. Answer the question it asks; `Weiß ich nicht` works too.
   - Afterwards: `scripts/demo.sh online`.
3. **Anything else:** show the saved report and talk through it. Don't debug live.

## If something goes wrong

| Problem | What to do |
|---|---|
| The model answers slowly | Keep talking about the step; the answer streams in. If it stalls, use the saved report for step 8. |
| The model does not answer at all | `scripts/demo.sh offline` (see [Safety net](#safety-net)). |
| "Ihre Nachricht wird kurz manuell geprüft" | That is the safety net working: the check was not certain. Say so; it is a good moment for step 7. |
| No access code in Mailpit | `Neuen Code anfordern` after a minute; check the Mailpit tab is on the right inbox. |
| Client link "nicht (mehr) gültig" | `scripts/demo.sh case` gives a new case and link in a few seconds. |
| The report does not appear | It is prepared after the client confirms; give it a minute. Otherwise use the saved report. |
| Anything else | `scripts/demo.sh status`, then the saved report. Don't debug live. |
