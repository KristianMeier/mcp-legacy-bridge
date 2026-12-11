"""Eksemplerne på læringssiden.

Kun spørgsmål, kald og forklaringer står her. Alle tal hentes fra databasen,
når man klikker. tests/test_web.py tjekker, at det naive svar er forkert, og at
serverens svar passer med facit fra evalueringen.
"""

from __future__ import annotations

from typing import Any

DEMOS: list[dict[str, Any]] = [
    {
        "id": "ordrer2005",
        "question": "Hvor mange ordrer fik vi i 2005?",
        "rule": "4.4",
        "rule_plain": "Datoer er gemt som tekst i to formater. Før 2006 stod dagen først, f.eks. 14-03-2005.",
        "arguments": {
            "name": "ordre",
            "filters": [{"field": "ordre_aar", "value": 2005}],
            "aggregates": [{"function": "count", "alias": "antal"}],
        },
        "call_plain": "Tæl ordrer, hvor ordreåret er 2005.",
        "sql_plain": "Serveren læser begge datoformater og laver dem om til rigtige datoer, før den tæller.",
        "answer": {"kind": "number", "field": "antal", "unit": "ordrer"},
        "naive_sql": "SELECT count(*) AS antal FROM ord_hdr WHERE odat LIKE '2005%'",
        "naive_field": "antal",
        "naive_plain": "Den leder efter datoer, der begynder med 2005. Men i 2005 stod året sidst.",
        "facit": "q13",
    },
    {
        "id": "kunder",
        "question": "Hvor mange kunder har vi?",
        "rule": "4.5",
        "rule_plain": "En kunde er kun slettet, når feltet SLETTET er J. Både N og et tomt felt betyder, at kunden findes.",
        "arguments": {
            "name": "kunde",
            "filters": [{"field": "slettet", "value": False}],
            "aggregates": [{"function": "count", "alias": "antal"}],
        },
        "call_plain": "Tæl kunder, der ikke er slettet.",
        "sql_plain": "Serveren behandler et tomt felt som ikke slettet.",
        "answer": {"kind": "number", "field": "antal", "unit": "kunder"},
        "naive_sql": "SELECT count(*) AS antal FROM kunde_mst WHERE slettet = 'N'",
        "naive_field": "antal",
        "naive_plain": "Den tæller kun kunder med N. De fleste kunder har et tomt felt og bliver glemt.",
        "facit": "q08",
    },
    {
        "id": "omsaetning",
        "question": "Hvad var omsætningen i 2025?",
        "rule": "4.7",
        "rule_plain": "Omsætning regnes ud fra fakturaerne, og kreditnotaer trækkes fra. Den regnes ikke ud fra ordrerne.",
        "arguments": {
            "name": "faktura",
            "filters": [{"field": "faktura_aar", "value": 2025}],
            "aggregates": [{"function": "sum", "field": "beloeb_ex_moms", "alias": "omsaetning"}],
        },
        "call_plain": "Læg fakturabeløbene fra 2025 sammen.",
        "sql_plain": "Kreditnotaer står som negative beløb, så summen trækker dem fra af sig selv.",
        "answer": {"kind": "number", "field": "omsaetning", "unit": "kr. ekskl. moms"},
        "naive_sql": "SELECT sum(totbel) AS omsaetning FROM ord_hdr WHERE odat LIKE '2025%'",
        "naive_field": "omsaetning",
        "naive_plain": "Den lægger ordrernes TOTBEL sammen. Feltet er ofte forkert, og annullerede ordrer er talt med.",
        "facit": "q05",
    },
    {
        "id": "top5",
        "question": "Hvilke 5 kunder har flest åbne ordrer over 10.000 kr.?",
        "rule": "4.1",
        "rule_plain": "En ordre er åben, når status er 1, 2, 3 eller 9. Status 9 betyder på hold og mangler i systemets egen kodeliste.",
        "arguments": {
            "name": "ordre",
            "filters": [
                {"field": "er_aaben", "value": True},
                {"field": "beloeb_ex_moms", "op": ">", "value": 10000},
            ],
            "group_by": ["kundenummer"],
            "aggregates": [{"function": "count", "alias": "antal"}],
            "order_by": [{"field": "antal", "direction": "desc"}, {"field": "kundenummer"}],
            "limit": 5,
        },
        "call_plain": "Find åbne ordrer over 10.000 kr., tæl dem pr. kunde, og vis de fem øverste.",
        "sql_plain": "Serveren regner beløbet ud fra ordrelinjerne, laver øre om til kroner og tæller dublerede linjer én gang.",
        "answer": {"kind": "ranking", "key": "kundenummer", "field": "antal", "unit": "åbne ordrer"},
        "naive_sql": (
            "SELECT knr AS kundenummer, count(*) AS antal FROM "
            "(SELECT h.onr, h.knr FROM ord_hdr h JOIN ord_lin l ON l.onr = h.onr WHERE h.stat_kd IN (1, 2, 3) "
            "GROUP BY h.onr, h.knr HAVING sum(l.ant * l.stk_pris) > 10000) x "
            "GROUP BY knr ORDER BY count(*) DESC, knr LIMIT 5"
        ),
        "naive_field": "antal",
        "naive_plain": "Den glemmer ordrer på hold og tror, at prisen er i kroner. Den er i øre, så grænsen bliver 100 kr.",
        "facit": "q02",
    },
]

# Ordrerne i toppen af siden: én for hver slags rod i databasen. "totbel" ser kun
# på de nyeste ordrer, så opslaget også er hurtigt på en travl computer.
PICKS = {
    "hold": "SELECT max(onr) AS onr FROM ord_hdr WHERE stat_kd = 9",
    "gammel": "SELECT min(onr) AS onr FROM ord_hdr WHERE odat LIKE '%-2005' AND stat_kd = 6",
    "ukendt": "SELECT max(onr) AS onr FROM ord_hdr WHERE odat = '00000000'",
    "totbel": (
        "SELECT max(h.onr) AS onr FROM ord_hdr h JOIN (SELECT onr, "
        "sum(ant * stk_pris / 100.0 * (1 - coalesce(rab_pct, 0) / 100.0)) AS kr FROM ord_lin WHERE onr > 248000 GROUP BY onr) b "
        "ON b.onr = h.onr WHERE h.stat_kd = 6 AND abs(h.totbel - b.kr) > 1000"
    ),
    "dublet": "SELECT max(onr) AS onr FROM (SELECT onr FROM ord_lin GROUP BY onr, linnr HAVING count(*) > 1) d",
}
