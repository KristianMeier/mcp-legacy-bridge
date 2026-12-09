"""Genererer syntetiske data til ORDRE2004-databasen.

Alt er syntetisk og deterministisk (fast seed og fast referencedato):

- 5.000 kunder (heraf ca. 150 dubletter) med dansk faker-lokalitet
- 50.000 ordrer fra 2004 til december 2026 med ordrelinjer og fakturaer
- CPR-numre fejler med vilje modulus 11-kontrollen. Alle personer er født før
  2007, hvor alle rigtige CPR-numre består kontrollen, så numrene kan ikke
  tilhøre rigtige personer.
- E-mails bruger kun de reserverede domæner example.com/.net/.org (RFC 2606).

Kør:  python legacy_db/generate.py            (springer over, hvis der er data)
      python legacy_db/generate.py --force    (tømmer tabellerne først)

Forbindelse: LEGACY_ADMIN_DSN eller POSTGRES_PASSWORD (+ LEGACY_DB_HOST/LEGACY_DB_PORT).
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import os
import random
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import asyncpg
from faker import Faker

SEED = 2004
REF_DATE = date(2026, 12, 1)  # "i dag" i datasættet
START_DATE = date(2004, 1, 5)
N_CUSTOMERS = 5000
N_DUPLICATES = 150
N_ORDERS = 50_000
OLD_FORMAT_BEFORE = date(2006, 1, 1)  # ODAT som DD-MM-ÅÅÅÅ før denne dato
TOTBEL_FROM = date(2008, 1, 1)  # TOTBEL er NULL før denne dato
CONVERSION_2011 = date(2011, 6, 1)  # linjedubletter på ordrer før konverteringen
DUP_LINK_FROM = date(2011, 1, 1)  # KNR_ERST blev indført i 2011

EMAIL_DOMAINS = ["example.com", "example.net", "example.org"]

VAREGRUPPER = {
    "IT1": ("Computere", [("Bærbar", 6000, 22000), ("Stationær PC", 5000, 16000), ("Server", 25000, 90000), ("Tablet", 2500, 9000)]),
    "IT2": ("Skærme og periferi", [("Skærm 24\"", 1200, 3000), ("Skærm 27\"", 2000, 6000), ("Dockingstation", 900, 2500), ("Tastatur", 150, 900), ("Mus", 80, 600), ("Headset", 300, 2500)]),
    "TLF": ("Mobil og telefoni", [("Mobiltelefon", 1500, 11000), ("IP-telefon", 600, 2500), ("Router", 400, 4000)]),
    "KTR": ("Kontorartikler", [("Kopipapir A4 (5 pk.)", 150, 260), ("Toner", 400, 1800), ("Kuglepenne (50 stk.)", 60, 180), ("Ringbind (10 stk.)", 90, 250), ("Post-it (12 pk.)", 70, 150)]),
    "MOB": ("Kontormøbler", [("Hæve-sænkebord", 3500, 9000), ("Kontorstol", 1500, 7500), ("Reol", 900, 3500), ("Skab", 1500, 6000)]),
    "SRV": ("Service og installation", [("Installation (time)", 650, 1100), ("Serviceaftale (år)", 2500, 25000), ("Opsætning", 900, 4500)]),
    "LIC": ("Software og licenser", [("Kontorpakke (licens)", 800, 3500), ("Antivirus (år)", 200, 900), ("Regnskabsprogram", 3000, 15000)]),
    "FRG": ("Fragt", [("Fragt", 49, 499)]),
}

KOMMUNER = ["Aarhus", "Odense", "Aalborg", "Esbjerg", "Vejle", "Randers", "Viborg", "Kolding", "Silkeborg", "Herning",
            "Horsens", "Roskilde", "Næstved", "Slagelse", "Holbæk", "Svendborg", "Hjørring", "Frederikshavn", "Skive", "Thisted"]

KODE_TAB_ROWS = [
    # Ordrestatus. Kode 9 blev aldrig tilføjet, og teksten for 5 er forældet.
    ("ORD", 1, "Oprettet"), ("ORD", 2, "Bekræftet"), ("ORD", 3, "Plukket"), ("ORD", 4, "Afsendt"),
    ("ORD", 5, "Leveret (ikke fakt.)"), ("ORD", 6, "Faktureret"), ("ORD", 7, "Annulleret"), ("ORD", 8, "Retur"),
    ("KUNDE", 1, "Aktiv"), ("KUNDE", 2, "Spærret"), ("KUNDE", 3, "Ophørt"),
    # Fakturastatus. Kode 5 mangler.
    ("FAKT", 0, "Kladde"), ("FAKT", 1, "Udstedt"), ("FAKT", 2, "Betalt"), ("FAKT", 3, "Rykket"), ("FAKT", 4, "Inkasso"),
]


def d8(d: date) -> str:
    return d.strftime("%Y%m%d")


def money(x: float | Decimal) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fake_cpr(rng: random.Random, birth: date) -> str:
    """Syntetisk CPR-nummer, der med vilje ikke består modulus 11-kontrollen."""
    weights = (4, 3, 2, 7, 6, 5, 4, 3, 2, 1)
    prefix = birth.strftime("%d%m%y")
    while True:
        tail = f"{rng.randint(0, 9999):04d}"
        digits = [int(c) for c in prefix + tail]
        if sum(w * d for w, d in zip(weights, digits)) % 11 != 0:
            return f"{prefix}-{tail}"


def messy_phone(rng: random.Random) -> str:
    n = f"{rng.randint(2, 9)}{rng.randint(0, 9_999_999):07d}"
    style = rng.random()
    if style < 0.35:
        return n
    if style < 0.65:
        return " ".join(n[i : i + 2] for i in range(0, 8, 2))
    if style < 0.85:
        return "+45 " + " ".join(n[i : i + 2] for i in range(0, 8, 2))
    return f"{n[:4]}-{n[4:]}"


@dataclass
class Customer:
    knr: int
    navn: str
    ktype: str
    cpr: str | None
    cvr: str | None
    adr: str | None
    postnr: str | None
    by: str | None
    tlf: str | None
    email: str | None
    oprdt: date
    slettet: str | None
    knr_erst: int | None
    kred_max: Decimal | None
    slgkd: int
    stat: int
    weight: float

    def row(self) -> tuple:
        return (self.knr, self.navn, self.ktype, self.cpr, self.cvr, self.adr, self.postnr, self.by, self.tlf,
                self.email, d8(self.oprdt), self.slettet, self.knr_erst, self.kred_max, self.slgkd, self.stat)


def make_customers(rng: random.Random, fake: Faker) -> list[Customer]:
    customers: list[Customer] = []
    knr = 10000
    base_n = N_CUSTOMERS - N_DUPLICATES
    span = (REF_DATE - START_DATE).days - 400
    for i in range(base_n):
        knr += rng.choice((1, 1, 1, 1, 2, 3))  # huller i nummerserien
        r = rng.random()
        ktype = "P" if r < 0.55 else ("E" if r < 0.95 else "O")
        oprdt = START_DATE - timedelta(days=rng.randint(0, 3000)) if rng.random() < 0.3 else START_DATE + timedelta(days=int(span * rng.random() ** 1.3))
        if ktype == "P":
            navn = fake.name()
            birth = date(rng.randint(1935, 2001), rng.randint(1, 12), rng.randint(1, 28))
            cpr, cvr = fake_cpr(rng, birth), None
            kred = None if rng.random() < 0.8 else money(5000)
        elif ktype == "E":
            navn = fake.company()
            cpr, cvr = None, f"{rng.randint(10_000_000, 99_999_999)}"
            kred = money(rng.choice((10000, 25000, 50000, 100000, 250000)))
        else:
            navn = f"{rng.choice(KOMMUNER)} Kommune" if rng.random() < 0.8 else f"{fake.city()} Skole"
            cpr, cvr = None, f"{rng.randint(10_000_000, 99_999_999)}"
            kred = money(500000)
        user = "".join(ch for ch in navn.lower().split(" ")[0] if ch.isalnum()) or "kunde"
        email = None if rng.random() < 0.3 else f"{user}{rng.randint(1, 999)}@{rng.choice(EMAIL_DOMAINS)}"
        tlf = None if rng.random() < 0.1 else messy_phone(rng)
        postnr = None if rng.random() < 0.02 else fake.postcode()
        stat = 1 if rng.random() < 0.92 else rng.choice((2, 3, 3))
        sr = rng.random()
        slettet = None if sr < 0.85 else ("N" if sr < 0.95 else "J")
        # Pareto-fordelte ordrevægte: få store kunder bestiller meget.
        weight = rng.paretovariate(1.2) * (3.0 if ktype in "EO" else 1.0)
        if stat == 3 or slettet == "J":
            weight *= 0.2
        customers.append(Customer(knr, navn, ktype, cpr, cvr, fake.street_address(), postnr, fake.city(), tlf, email,
                                  oprdt, slettet, None, kred, rng.randint(1, 12), stat, weight))

    # Dubletter: samme kunde oprettet igen med et nyt nummer og et lidt anderledes navn.
    originals = rng.sample(customers, N_DUPLICATES)
    for orig in originals:
        knr += rng.randint(1, 3)
        variant = rng.choice((orig.navn.upper(), orig.navn + " ", orig.navn.replace(" A/S", " AS").replace(" ApS", " Aps"), "  " + orig.navn))
        new_opr = orig.oprdt + timedelta(days=rng.randint(200, 4000))
        if new_opr >= REF_DATE:
            new_opr = REF_DATE - timedelta(days=rng.randint(30, 300))
        dup = Customer(knr, variant, orig.ktype, orig.cpr, orig.cvr, orig.adr, orig.postnr, orig.by, orig.tlf,
                       orig.email, new_opr, None, None, orig.kred_max, orig.slgkd, 1, orig.weight)
        customers.append(dup)
        if rng.random() < 0.6:
            orig.slettet = "J"
        if new_opr >= DUP_LINK_FROM and rng.random() < 0.6:
            orig.knr_erst = dup.knr
        orig.weight *= 0.4
    return customers


def make_products(rng: random.Random) -> list[tuple]:
    rows = []
    for grp, (_, items) in VAREGRUPPER.items():
        for base, lo, hi in items:
            variants = 1 if grp == "FRG" else rng.randint(4, 14)
            for v in range(variants):
                vnr = f"{grp}-{len(rows) + 1:05d}"
                name = base if variants == 1 else f"{base} model {chr(65 + v)}{rng.randint(100, 999)}"
                liste = money(rng.uniform(lo, hi))
                kost = money(float(liste) * rng.uniform(0.55, 0.8))
                udg = "J" if rng.random() < 0.15 else None
                rows.append((vnr, name, grp, kost, liste, udg))
    return rows


def order_status(rng: random.Random, age: int) -> int:
    if age > 120:
        table = ((6, 0.888), (7, 0.07), (8, 0.03), (9, 0.002), (5, 0.01))
    elif age > 30:
        table = ((6, 0.70), (5, 0.10), (4, 0.05), (7, 0.08), (9, 0.04), (8, 0.03))
    else:
        table = ((1, 0.25), (2, 0.25), (3, 0.15), (4, 0.10), (5, 0.05), (9, 0.05), (7, 0.05), (6, 0.10))
    r, acc = rng.random(), 0.0
    for code, p in table:
        acc += p
        if r < acc:
            return code
    return table[0][0]


def generate(seed: int = SEED) -> dict[str, list[tuple]]:
    rng = random.Random(seed)
    fake = Faker("da_DK")
    fake.seed_instance(seed)

    customers = make_customers(rng, fake)
    products = make_products(rng)
    by_group: dict[str, list[tuple]] = {}
    for p in products:
        by_group.setdefault(p[2], []).append(p)
    group_names = [g for g in VAREGRUPPER if g != "FRG"]
    group_weights = [3, 4, 2, 6, 2, 2, 2]

    # Ordredatoer med stigende aktivitet over tid.
    total_days = (REF_DATE - START_DATE).days
    dates = sorted(START_DATE + timedelta(days=int(total_days * rng.random() ** 0.6)) for _ in range(N_ORDERS))

    cum_weights = list(itertools.accumulate(c.weight for c in customers))
    by_knr = {c.knr: c for c in customers}
    orders, lines, invoices = [], [], []
    onr = 100000
    fnr = 500000
    migrated = False
    for odate in dates:
        if not migrated and odate >= OLD_FORMAT_BEFORE:
            onr = 200000  # nummerserien skiftede ved flytningen til SQL Server i 2006
            migrated = True
        onr += 1
        eligible = [c for c in rng.choices(customers, cum_weights=cum_weights, k=6) if c.oprdt <= odate]
        cust = eligible[0] if eligible else rng.choice(customers)
        if cust.knr_erst and rng.random() < 0.7:
            cust = by_knr.get(cust.knr_erst, cust)
        age = (REF_DATE - odate).days
        status = order_status(rng, age)

        # Linjer
        n_lines = min(8, 1 + int(rng.expovariate(0.6)))
        order_lines = []
        for linnr in range(1, n_lines + 1):
            grp = rng.choices(group_names, weights=group_weights)[0]
            vnr, _, _, _, liste, _ = rng.choice(by_group[grp])
            ant = Decimal(rng.randint(1, 40 if grp == "KTR" else 6))
            pris_oere = int(float(liste) * 100 * rng.uniform(0.9, 1.0))
            rab = None if rng.random() < 0.7 else Decimal(rng.choice((5, 10, 15, 20)))
            order_lines.append((onr, linnr, vnr, ant, pris_oere, rab))
        if rng.random() < 0.6:
            frg = by_group["FRG"][0]
            order_lines.append((onr, n_lines + 1, frg[0], Decimal(1), int(rng.choice((49, 99, 149, 299, 499)) * 100), None))

        total = sum(
            (Decimal(l[4]) / 100) * l[3] * (1 - (l[5] or Decimal(0)) / 100) for l in order_lines
        )
        total = money(total)
        lines.extend(order_lines)
        if odate < CONVERSION_2011:
            for l in order_lines:
                if rng.random() < 0.015:
                    lines.append(l)  # dublet fra konverteringen i 2011

        if odate < TOTBEL_FROM:
            totbel = None
        elif rng.random() < 0.03:
            totbel = money(float(total) * rng.uniform(0.7, 1.3))  # forældet total
        else:
            totbel = total

        odat = ("00000000" if rng.random() < 0.003 else
                (odate.strftime("%d-%m-%Y") if odate < OLD_FORMAT_BEFORE else d8(odate)))
        ldate = None
        ldat = None
        if status in (4, 5, 6, 8):
            ldate = odate + timedelta(days=rng.randint(1, 14))
            if ldate > REF_DATE:
                ldate = REF_DATE
            ldat = "00000000" if rng.random() < 0.01 else d8(ldate)
        bem = None if rng.random() < 0.9 else rng.choice(("Ring før levering", "Levering ved bagdør", "Haster!", "Afhentes", "Se mail", "Kunde vil have kreditnota"))
        orders.append((onr, cust.knr, odat, ldat, status, totbel, cust.slgkd, bem))

        # Fakturaer
        if status in (6, 8):
            fdate = (ldate or odate) + timedelta(days=rng.randint(0, 3))
            forf = fdate + timedelta(days=rng.choice((8, 14, 30)))
            days_since_due = (REF_DATE - forf).days
            r = rng.random()
            if days_since_due < 0:
                fstat, betalt = (1, None) if r < 0.8 else (2, fdate + timedelta(days=rng.randint(1, 8)))
            elif r < 0.9:
                fstat, betalt = 2, forf + timedelta(days=rng.randint(-10, 20))
            elif r < 0.95:
                fstat, betalt = (3, None) if days_since_due < 365 else (5, None)
            elif r < 0.98:
                fstat, betalt = (4, None) if days_since_due < 730 else (5, None)
            else:
                fstat, betalt = 1, None
            fnr += 1
            moms = money(total * Decimal("0.25"))
            invoices.append((fnr, onr, cust.knr, "F", d8(fdate), d8(forf), d8(betalt) if betalt else None, total, moms, fstat))
            if status == 8:
                fnr += 1
                kdate = fdate + timedelta(days=rng.randint(5, 40))
                if kdate > REF_DATE:
                    kdate = REF_DATE
                invoices.append((fnr, onr, cust.knr, "K", d8(kdate), d8(kdate), d8(kdate), -total, -moms, 2))

    return {
        "kunde_mst": [c.row() for c in customers],
        "vare_tab": products,
        "ord_hdr": orders,
        "ord_lin": lines,
        "fakt_x": invoices,
        "kode_tab": KODE_TAB_ROWS,
    }


COLUMNS = {
    "kunde_mst": ["knr", "knavn", "ktype", "cprnr", "cvrnr", "adr1", "postnr", "bynavn", "tlf", "email", "oprdt", "slettet", "knr_erst", "kred_max", "slgkd", "stat_kd"],
    "vare_tab": ["vnr", "vtxt", "vgrp", "kostpris", "listepris", "udgaaet"],
    "ord_hdr": ["onr", "knr", "odat", "ldat", "stat_kd", "totbel", "slgkd", "bem"],
    "ord_lin": ["onr", "linnr", "vnr", "ant", "stk_pris", "rab_pct"],
    "fakt_x": ["fnr", "onr", "knr", "ftype", "fdat", "forf_dt", "betalt_dt", "bel_ex", "moms", "stat_kd"],
    "kode_tab": ["ktype", "kode", "ktxt"],
}


def admin_dsn() -> str:
    if dsn := os.environ.get("LEGACY_ADMIN_DSN"):
        return dsn
    pw = os.environ.get("POSTGRES_PASSWORD")
    if not pw:
        sys.exit("Sæt LEGACY_ADMIN_DSN eller POSTGRES_PASSWORD")
    host = os.environ.get("LEGACY_DB_HOST", "127.0.0.1")
    port = os.environ.get("LEGACY_DB_PORT", "54329")
    return f"postgresql://postgres:{pw}@{host}:{port}/legacy"


async def load(force: bool) -> None:
    conn = None
    for attempt in range(30):
        try:
            conn = await asyncpg.connect(admin_dsn())
            break
        except (OSError, asyncpg.CannotConnectNowError):
            await asyncio.sleep(1)
    if conn is None:
        sys.exit("Kunne ikke forbinde til databasen")
    try:
        existing = await conn.fetchval("SELECT count(*) FROM kunde_mst")
        if existing and not force:
            print(f"Databasen har allerede {existing} kunder. Brug --force for at generere igen.")
            return
        data = generate()
        async with conn.transaction():
            await conn.execute("TRUNCATE kunde_mst, vare_tab, ord_hdr, ord_lin, fakt_x, kode_tab")
            for table, rows in data.items():
                await conn.copy_records_to_table(table, records=rows, columns=COLUMNS[table])
                print(f"{table}: {len(rows)} rækker")
        await conn.execute("ANALYZE")
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="tøm tabellerne og generér igen")
    args = parser.parse_args()
    asyncio.run(load(args.force))


if __name__ == "__main__":
    main()
