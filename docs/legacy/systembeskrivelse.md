# Systembeskrivelse: ORDRE2004

*Version 3.2. Oprindeligt Word-dokument "ORDRE2004_systembeskrivelse_v3_2_FINAL_rettet.doc", konverteret til Markdown. Afsnitsnumrene er bevaret, fordi de bruges i sager og mails.*

| Version | Dato | Ændring | Initialer |
|---|---|---|---|
| 1.0 | 12.03.2004 | Første udgave (Access-databasen) | PK |
| 2.0 | 09.01.2006 | Flytning til SQL Server, nyt ordrenummerformat | PK/LM |
| 2.3 | 14.02.2008 | TOTBEL indført på ordrehovedet | LM |
| 3.0 | 20.06.2011 | Konvertering af ordrelinjer, KNR_ERST indført | HJ |
| 3.2 | 03.10.2014 | Afsnit 4 om forretningsregler gennemskrevet | HJ |

> NB: Dokumentet er ikke opdateret siden 2014. Spørg HJ, hvis noget ikke passer. (HJ er gået på pension.)

---

## 1. Indledning

ORDRE2004 er virksomhedens ordre- og kundesystem. Det håndterer kunder, varer, ordrer og fakturaer. Systemet blev bygget i Access i 2004 og flyttet til SQL Server i januar 2006. Ved flytningen skiftede ordrenumrene fra serien 100001 og opefter til serien 200001 og opefter.

Databasen har ingen fremmednøgler. Sammenhængene mellem tabellerne håndhæves kun af klientprogrammet og er beskrevet i afsnit 2.

## 2. Tabeller

### 2.1 KUNDE_MST (kundestamdata)

| Kolonne | Betydning |
|---|---|
| KNR | Kundenummer. Primærnøgle. Der er huller i nummerserien. |
| KNAVN | Kundens navn. Kan have ekstra mellemrum og forskellig stavning, se 4.6. |
| KTYPE | Kundetype: `P` privat, `E` erhverv, `O` offentlig. |
| CPRNR | CPR-nummer, kun for privatkunder. Personfølsomt. |
| CVRNR | CVR-nummer, kun for erhverv og offentlige kunder. |
| ADR1, POSTNR, BYNAVN | Adresse. POSTNR kan mangle. |
| TLF | Telefonnummer. Fritekst, så formatet varierer (`12345678`, `12 34 56 78`, `+45 12 34 56 78`, `1234-5678`). Personoplysning. |
| EMAIL | E-mail. Personoplysning. Mangler for ca. hver tredje kunde. |
| OPRDT | Oprettelsesdato som tekst `ÅÅÅÅMMDD`. |
| SLETTET | `J` betyder slettet. `N` og tom (NULL) betyder **ikke** slettet. Se 4.5. |
| KNR_ERST | "Erstattet af": kundenummeret på den nye kunde, hvis kunden er en dublet. Indført i 2011, se 4.6. |
| KRED_MAX | Kreditmaksimum i kr. Tom betyder ingen kredit (kontant eller forudbetaling). |
| SLGKD | Sælgerkode 1-12. |
| STAT_KD | Kundestatus, se 3.2. |

### 2.2 VARE_TAB (varer)

| Kolonne | Betydning |
|---|---|
| VNR | Varenummer, f.eks. `IT1-00012`. De tre første tegn er varegruppen. |
| VTXT | Varetekst. |
| VGRP | Varegruppe, se 3.4. |
| KOSTPRIS | Kostpris i kr. ekskl. moms. |
| LISTEPRIS | Listepris i kr. ekskl. moms. |
| UDGAAET | `J` betyder udgået. Udgåede varer kan stadig stå på gamle ordrer. |

### 2.3 ORD_HDR (ordrehoved)

| Kolonne | Betydning |
|---|---|
| ONR | Ordrenummer. Primærnøgle. |
| KNR | Kundenummer. Peger på KUNDE_MST.KNR. |
| ODAT | Ordredato som tekst. Se 4.4 om formatet. |
| LDAT | Leveringsdato som tekst `ÅÅÅÅMMDD`. `00000000` betyder ukendt. Tom, hvis ordren ikke er leveret. |
| STAT_KD | Ordrestatus, se 3.1. |
| TOTBEL | Ordretotal i kr. ekskl. moms. **Må ikke bruges**, se 4.3. |
| SLGKD | Sælgerkode på ordretidspunktet. |
| BEM | Bemærkning (fritekst). |

### 2.4 ORD_LIN (ordrelinjer)

| Kolonne | Betydning |
|---|---|
| ONR | Ordrenummer. Peger på ORD_HDR.ONR. |
| LINNR | Linjenummer inden for ordren. |
| VNR | Varenummer. Peger på VARE_TAB.VNR. |
| ANT | Antal. |
| STK_PRIS | Stykpris i **øre** ekskl. moms. (Ja, øre. Det var sådan i Access.) |
| RAB_PCT | Rabat i procent. Tom betyder 0. |

Tabellen har ingen primærnøgle. Se 4.2 om dubletter.

### 2.5 FAKT_X (fakturaer)

Tabellen hed oprindeligt FAKTURA. Den blev udvidet og omdøbt til FAKT_X i 2006.

| Kolonne | Betydning |
|---|---|
| FNR | Fakturanummer. Primærnøgle. |
| ONR | Ordrenummer. |
| KNR | Kundenummer (kopieret fra ordren). |
| FTYPE | `F` faktura, `K` kreditnota. |
| FDAT | Fakturadato `ÅÅÅÅMMDD`. |
| FORF_DT | Forfaldsdato `ÅÅÅÅMMDD`. |
| BETALT_DT | Betalingsdato `ÅÅÅÅMMDD`. Tom betyder ikke betalt. |
| BEL_EX | Beløb i kr. ekskl. moms. Negativt på kreditnotaer. |
| MOMS | Moms i kr. (25 %). |
| STAT_KD | Fakturastatus, se 3.3. |

### 2.6 KODE_TAB (kodetabel)

Kodetabellen skulle indeholde teksterne til alle statuskoder, men den er ikke blevet vedligeholdt. **Ordrestatus 9 og fakturastatus 5 mangler**, og teksten for ordrestatus 5 er forældet. Brug kodelisten i afsnit 3.

## 3. Koder

### 3.1 Ordrestatus (ORD_HDR.STAT_KD)

| Kode | Betydning | Bemærkning |
|---|---|---|
| 1 | Oprettet | Ordren er tastet, men ikke bekræftet over for kunden. |
| 2 | Bekræftet | Ordrebekræftelse er sendt. |
| 3 | Plukket | Varerne er plukket på lageret. |
| 4 | Afsendt | Varerne er sendt, men ikke kvitteret som leveret. |
| 5 | Leveret, afventer fakturering | Kaldes "Leveret (ikke fakt.)" i KODE_TAB. |
| 6 | Faktureret | Ordren er afsluttet. |
| 7 | Annulleret | Ordren er annulleret og må ikke faktureres. Annullerede ordrer tæller ikke med i salgsstatistik. |
| 8 | Returneret | Ordren er faktureret og derefter krediteret med en kreditnota. |
| 9 | På hold | Ordren er sat i bero, typisk pga. kredit eller manglende varer. Findes ikke i KODE_TAB. |

### 3.2 Kundestatus (KUNDE_MST.STAT_KD)

| Kode | Betydning |
|---|---|
| 1 | Aktiv |
| 2 | Spærret (der må ikke tages nye ordrer, typisk pga. restance) |
| 3 | Ophørt |

### 3.3 Fakturastatus (FAKT_X.STAT_KD)

| Kode | Betydning |
|---|---|
| 0 | Kladde (ikke sendt) |
| 1 | Udstedt |
| 2 | Betalt |
| 3 | Rykket |
| 4 | Sendt til inkasso |
| 5 | Afskrevet (tab på debitor). Findes ikke i KODE_TAB. |

### 3.4 Varegrupper (VARE_TAB.VGRP)

| Kode | Varegruppe |
|---|---|
| IT1 | Computere |
| IT2 | Skærme og periferi |
| TLF | Mobil og telefoni |
| KTR | Kontorartikler |
| MOB | Kontormøbler |
| SRV | Service og installation |
| LIC | Software og licenser |
| FRG | Fragt |

### 3.5 Kundetype (KUNDE_MST.KTYPE)

`P` privat, `E` erhverv, `O` offentlig.

## 4. Forretningsregler

### 4.1 Åbne ordrer

En ordre er **åben**, når STAT_KD er 1, 2, 3 eller 9. Ordrer på hold (9) regnes som åbne, også selvom de er gamle. Ordrer med status 4 og 5 er under afslutning og regnes ikke som åbne. Status 6, 7 og 8 er lukkede.

### 4.2 Ordrens beløb

Ordrens beløb beregnes altid fra ordrelinjerne:

    beløb = sum over linjer af  ANT * STK_PRIS / 100 * (1 - RAB_PCT / 100)

STK_PRIS er i øre, så der skal divideres med 100 for at få kroner. Tom RAB_PCT betyder 0. Beløbet er ekskl. moms. Moms er 25 %.

Ved konverteringen i juni 2011 blev nogle ordrelinjer på ældre ordrer (ordredato før 1. juni 2011) dubleret. En dublet har samme ONR og LINNR som en anden linje. **Hver kombination af ONR og LINNR må kun tælles én gang.**

Fragt (varegruppe FRG) er en del af ordrens beløb, men tælles ikke med i vareomsætning pr. varegruppe.

### 4.3 TOTBEL

TOTBEL blev indført i 2008 og er tom for ældre ordrer. Feltet opdateres ikke, når ordrelinjer ændres, så det er forkert for en del ordrer. **Brug aldrig TOTBEL. Beregn beløbet efter 4.2.**

### 4.4 Datoer

Alle datoer er gemt som tekst. Ordredatoen (ODAT) har to formater:

- Ordrer oprettet i Access før 1. januar 2006: `DD-MM-ÅÅÅÅ`
- Ordrer fra SQL Server-tiden: `ÅÅÅÅMMDD`

`00000000` betyder, at datoen er ukendt (fejl ved indtastning). Sådanne ordrer tælles med i antal, men ikke i opgørelser pr. periode.

Alle andre datofelter (OPRDT, LDAT, FDAT, FORF_DT, BETALT_DT) er `ÅÅÅÅMMDD`.

### 4.5 Slettede kunder

En kunde er slettet, når SLETTET = `J`. Både `N` og tom betyder, at kunden ikke er slettet. Slettede kunder skal ikke med i kundelister, men deres ordrer og fakturaer tæller med i omsætning og statistik.

### 4.6 Dubletter af kunder

Samme kunde er nogle gange oprettet flere gange, typisk når en kunde kommer tilbage efter flere år, eller når navnet er stavet anderledes. Dubletter kendes på samme CPR-nummer (privat) eller CVR-nummer (erhverv og offentlig).

Fra 2011 udfyldes KNR_ERST på den gamle kunde med den nye kundes nummer. Ældre dubletter er ikke markeret. Den gældende kunde er den med nyeste OPRDT. Ordrer kan ligge på både den gamle og den nye kunde.

I opgørelser pr. kunde regnes der pr. kundenummer, medmindre andet er aftalt.

### 4.7 Omsætning

Omsætning opgøres fra fakturaerne, ikke fra ordrerne: summen af BEL_EX for fakturaer (`F`) minus kreditnotaer (`K`) i perioden, opgjort efter fakturadato (FDAT). Da kreditnotaer har negativt BEL_EX, er omsætningen blot summen af BEL_EX. Beløbet er ekskl. moms.

### 4.8 Restance og forfaldne fakturaer

En faktura er **forfalden**, når FTYPE = `F`, BETALT_DT er tom, STAT_KD er 1, 3 eller 4, og FORF_DT er før dags dato. Afskrevne fakturaer (5) tæller ikke med i restancen.

### 4.9 Kredit

Tom KRED_MAX betyder, at kunden ikke har kredit og skal betale kontant eller forud. Spærrede kunder (status 2) må ikke få nye ordrer, uanset kreditmaksimum.

### 4.10 Personoplysninger

CPRNR, TLF og EMAIL er personoplysninger. CPR-numre må kun ses af økonomiafdelingen (fakturering af privatkunder). Kundeservice må se telefon og e-mail. Analyser og rapporter må ikke indeholde personoplysninger.

### 4.11 Sælgere

SLGKD på ordren er sælgeren på ordretidspunktet. SLGKD på kunden er kundens nuværende sælger. Provision beregnes af SLGKD på ordren.
