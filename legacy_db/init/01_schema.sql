-- ORDRE2004: ordre- og kundesystem, oprindeligt på Access/Jet, flyttet til SQL
-- Server i 2006, og nu til Postgres. Skemaet er gengivet, som det står:
-- kryptiske navne, tal som statuskoder, datoer som tekst og ingen fremmednøgler.
-- Tabelnavne er uden anførselstegn, så Postgres gemmer dem med små bogstaver;
-- dokumentationen bruger de oprindelige store bogstaver.

CREATE TABLE KUNDE_MST (
    KNR         INTEGER PRIMARY KEY,         -- kundenummer
    KNAVN       VARCHAR(60),                 -- navn
    KTYPE       CHAR(1),                     -- P privat, E erhverv, O offentlig
    CPRNR       VARCHAR(11),                 -- kun privatkunder, DDMMÅÅ-XXXX
    CVRNR       VARCHAR(8),                  -- kun erhverv og offentlig
    ADR1        VARCHAR(60),
    POSTNR      VARCHAR(4),
    BYNAVN      VARCHAR(40),
    TLF         VARCHAR(20),                 -- fritekst, mange formater
    EMAIL       VARCHAR(80),
    OPRDT       VARCHAR(8),                  -- oprettelsesdato, ÅÅÅÅMMDD
    SLETTET     CHAR(1),                     -- 'J' = slettet. NULL og 'N' betyder ikke slettet
    KNR_ERST    INTEGER,                     -- erstattet af (dubletter), udfyldt fra 2011
    KRED_MAX    NUMERIC(12, 2),              -- kreditmaksimum i kr. NULL = ingen kredit
    SLGKD       SMALLINT,                    -- sælgerkode
    STAT_KD     SMALLINT                     -- 1 aktiv, 2 spærret, 3 ophørt
);

CREATE TABLE VARE_TAB (
    VNR         VARCHAR(12) PRIMARY KEY,     -- varenummer
    VTXT        VARCHAR(80),
    VGRP        CHAR(3),                     -- varegruppe, se systembeskrivelsen
    KOSTPRIS    NUMERIC(10, 2),              -- kr. ekskl. moms
    LISTEPRIS   NUMERIC(10, 2),              -- kr. ekskl. moms
    UDGAAET     CHAR(1)                      -- 'J' = udgået
);

CREATE TABLE ORD_HDR (
    ONR         INTEGER PRIMARY KEY,         -- ordrenummer
    KNR         INTEGER,                     -- kundenummer (ingen fremmednøgle)
    ODAT        VARCHAR(10),                 -- ordredato: ÅÅÅÅMMDD, før 2006 DD-MM-ÅÅÅÅ
    LDAT        VARCHAR(8),                  -- leveringsdato ÅÅÅÅMMDD, '00000000' = ukendt
    STAT_KD     SMALLINT,                    -- se KODE_TAB og systembeskrivelsen
    TOTBEL      NUMERIC(12, 2),              -- totalbeløb ekskl. moms. Upålidelig, se 4.3
    SLGKD       SMALLINT,
    BEM         VARCHAR(200)                 -- bemærkning
);

CREATE TABLE ORD_LIN (
    ONR         INTEGER,                     -- ordrenummer (ingen fremmednøgle)
    LINNR       SMALLINT,
    VNR         VARCHAR(12),
    ANT         NUMERIC(9, 2),               -- antal
    STK_PRIS    INTEGER,                     -- stykpris i ØRE ekskl. moms
    RAB_PCT     NUMERIC(5, 2)                -- rabat i procent, NULL = 0
    -- Ingen primærnøgle: konverteringen i 2011 lavede dubletter af linjer.
);

CREATE TABLE FAKT_X (
    FNR         INTEGER PRIMARY KEY,         -- fakturanummer
    ONR         INTEGER,                     -- ordrenummer
    KNR         INTEGER,
    FTYPE       CHAR(1),                     -- F faktura, K kreditnota
    FDAT        VARCHAR(8),                  -- fakturadato ÅÅÅÅMMDD
    FORF_DT     VARCHAR(8),                  -- forfaldsdato ÅÅÅÅMMDD
    BETALT_DT   VARCHAR(8),                  -- betalingsdato, NULL = ikke betalt
    BEL_EX      NUMERIC(12, 2),              -- beløb ekskl. moms (negativt på kreditnotaer)
    MOMS        NUMERIC(12, 2),
    STAT_KD     SMALLINT                     -- 0 kladde, 1 udstedt, 2 betalt, 3 rykket, 4 inkasso, 5 afskrevet
);

-- Kodetabellen blev aldrig holdt ved lige. Nogle koder mangler, og nogle
-- tekster er forældede. Den fulde ordbog står i systembeskrivelsen.
CREATE TABLE KODE_TAB (
    KTYPE       VARCHAR(8),
    KODE        SMALLINT,
    KTXT        VARCHAR(40)
);

CREATE INDEX ix_ord_hdr_knr ON ORD_HDR (KNR);
CREATE INDEX ix_ord_lin_onr ON ORD_LIN (ONR);
CREATE INDEX ix_fakt_x_onr ON FAKT_X (ONR);
