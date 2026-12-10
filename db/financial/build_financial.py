"""Build db/financial/financial.sql.gz: the PKDD'99 Czech bank ("Berka") data for PostgreSQL.

Source: the cleaned parquet files in github.com/hadley/loan-application (pinned commit below),
which come from the PKDD'99 Financial dataset as published by the Prague Relational Learning
Repository. That repository has no licence file, so this project does not redistribute the data:
run this script once to download it and generate the SQL locally.

    pip install pyarrow
    python db/financial/build_financial.py

Table and column names match the `financial` database of the BIRD text-to-SQL benchmark, so the
BIRD questions in eval/bird_financial.jsonl run against it. The COMMENT ON statements are the
business glossary: the agent reads them at startup and sees them in its schema prompt.
"""

import gzip
import hashlib
import io
import sys
import urllib.request
from pathlib import Path

import pyarrow.parquet as pq

COMMIT = "d7f38a0e36a3fef7637fd9046c115a12eac5b870"
BASE = f"https://raw.githubusercontent.com/hadley/loan-application/{COMMIT}/data"
SHA256 = {
    "district": "cbe4a4581c0cf7f405f7f1464742927ea97ab7282ec30b93a5037f64acf06337",
    "account": "e0b7e03c038ab375703f958bb88fe89d0a89e535be9beb0999f91bca3fb6d07d",
    "client": "6352910172db2b2df999da78b23bf509dbae20287063e364aadde7a1bd63f93e",
    "disp": "feb49ce294e5af64ec6c26eb7a64c3eda3300994d2e225af7c090ef1faa86a61",
    "loan": "5bf0a22eb385f476303f7a75b8c86b5546d77a34ea7c73d1ecea71df853fa3c6",
    "card": "97fd9958a59525c022f302b4a6310add5f8aa55f719a47345e854feba91da7af",
    "order": "c025540deeabd9a29f595746556329c6ac7cfbebc3147d99f12677112cf6e0ad",
    "trans": "f974defa617b6b641fdbb5fe84c834914c9f696dd93e5d94579b3dbf7f761622",
}
OUT = Path(__file__).with_name("financial.sql.gz")

DATABASE_COMMENT = (
    "Anonymised data of a Czech bank, 1993-1998 (PKDD'99 Financial dataset): clients, accounts, "
    "transactions, loans, credit cards, standing orders and district demographics. Amounts are in "
    "Czech koruna (CZK). Many coded values are Czech words; the column comments give their meaning."
)

# (table, DDL columns, primary key, foreign keys, table comment, {column: comment})
TABLES = [
    (
        "district",
        # Lower case, so both a3 and an unquoted A3 (as BIRD's SQL writes it) resolve.
        [("district_id", "integer"), ("a2", "text"), ("a3", "text")]
        + [(f"a{i}", "double precision") for i in range(4, 17)],
        "district_id",
        [],
        "Demographic data per district. Columns a2-a16 keep their original codes.",
        {
            "a2": "district name",
            "a3": "region, e.g. 'Prague', 'central Bohemia', 'east Bohemia', 'north Moravia'",
            "a4": "number of inhabitants",
            "a5": "number of municipalities with fewer than 500 inhabitants",
            "a6": "number of municipalities with 500-1999 inhabitants",
            "a7": "number of municipalities with 2000-9999 inhabitants",
            "a8": "number of municipalities with 10000 or more inhabitants",
            "a9": "number of cities",
            "a10": "ratio of urban inhabitants, in percent",
            "a11": "average salary",
            "a12": "unemployment rate 1995, in percent",
            "a13": "unemployment rate 1996, in percent",
            "a14": "number of entrepreneurs per 1000 inhabitants",
            "a15": "number of committed crimes 1995",
            "a16": "number of committed crimes 1996",
        },
    ),
    (
        "account",
        [("account_id", "integer"), ("district_id", "integer"), ("frequency", "text"), ("date", "date")],
        "account_id",
        [("district_id", "district", "district_id")],
        "Bank accounts.",
        {
            "district_id": "district of the branch that holds the account",
            "frequency": "statement issuance frequency: 'POPLATEK MESICNE' = monthly, "
            "'POPLATEK TYDNE' = weekly, 'POPLATEK PO OBRATU' = after each transaction",
            "date": "date the account was opened",
        },
    ),
    (
        "client",
        [("client_id", "integer"), ("gender", "text"), ("birth_date", "date"), ("district_id", "integer")],
        "client_id",
        [("district_id", "district", "district_id")],
        "Bank clients.",
        {"gender": "'F' = female, 'M' = male", "district_id": "district where the client lives"},
    ),
    (
        "disp",
        [("disp_id", "integer"), ("client_id", "integer"), ("account_id", "integer"), ("type", "text")],
        "disp_id",
        [("client_id", "client", "client_id"), ("account_id", "account", "account_id")],
        "Dispositions: which client may operate which account.",
        {
            "type": "'OWNER' = account owner (can issue orders and apply for loans), "
            "'DISPONENT' = authorised user"
        },
    ),
    (
        "loan",
        [
            ("loan_id", "integer"),
            ("account_id", "integer"),
            ("date", "date"),
            ("amount", "double precision"),
            ("duration", "double precision"),
            ("payments", "double precision"),
            ("status", "text"),
        ],
        "loan_id",
        [("account_id", "account", "account_id")],
        "Loans. An account has at most one loan.",
        {
            "date": "date the loan was granted",
            "amount": "loan amount in CZK",
            "duration": "duration in months",
            "payments": "monthly payment in CZK",
            "status": "'A' = contract finished, no problems; 'B' = contract finished, loan not paid; "
            "'C' = running contract, OK so far; 'D' = running contract, client in debt",
        },
    ),
    (
        "card",
        [("card_id", "integer"), ("disp_id", "integer"), ("type", "text"), ("issued", "date")],
        "card_id",
        [("disp_id", "disp", "disp_id")],
        "Credit cards, issued to a disposition.",
        {"type": "'junior', 'classic' or 'gold'", "issued": "date the card was issued"},
    ),
    (
        "order",
        [
            ("order_id", "integer"),
            ("account_id", "integer"),
            ("bank_to", "text"),
            ("account_to", "integer"),
            ("amount", "double precision"),
            ("k_symbol", "text"),
        ],
        "order_id",
        [("account_id", "account", "account_id")],
        'Standing (permanent) payment orders. "order" is a reserved word: always write it in double quotes.',
        {
            "bank_to": "two-letter code of the recipient's bank",
            "account_to": "recipient's account number",
            "amount": "debited amount in CZK",
            "k_symbol": "payment purpose: 'POJISTNE' = insurance, 'SIPO' = household, "
            "'LEASING' = leasing, 'UVER' = loan payment, '' = not specified",
        },
    ),
    (
        "trans",
        [
            ("trans_id", "integer"),
            ("account_id", "integer"),
            ("date", "date"),
            ("type", "text"),
            ("operation", "text"),
            ("amount", "integer"),
            ("balance", "integer"),
            ("k_symbol", "text"),
            ("bank", "text"),
            ("account", "integer"),
        ],
        "trans_id",
        [("account_id", "account", "account_id")],
        "Account transactions (about one million rows).",
        {
            "type": "'PRIJEM' = credit (money in), 'VYDAJ' = debit (money out), 'VYBER' = cash withdrawal",
            "operation": "'VYBER KARTOU' = credit card withdrawal, 'VKLAD' = cash deposit, "
            "'PREVOD Z UCTU' = collection from another bank, 'VYBER' = cash withdrawal, "
            "'PREVOD NA UCET' = remittance to another bank",
            "amount": "transaction amount in CZK",
            "balance": "account balance after the transaction, in CZK",
            "k_symbol": "purpose: 'POJISTNE' = insurance payment, 'SLUZBY' = payment for statement, "
            "'UROK' = interest credited, 'SANKC. UROK' = penalty interest on negative balance, "
            "'SIPO' = household, 'DUCHOD' = old-age pension, 'UVER' = loan payment",
            "bank": "two-letter code of the partner's bank",
            "account": "partner's account number",
        },
    ),
]


def q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def copy_value(value) -> str:
    if value is None:
        return r"\N"
    if isinstance(value, float) and value.is_integer():
        value = int(value) if abs(value) < 1e15 else value
    text = str(value)
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def download(table: str) -> bytes:
    url = f"{BASE}/{table}.parquet"
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SHA256[table]:
        sys.exit(f"Checksum mismatch for {table}.parquet: got {digest}")
    return data


def main() -> None:
    out = io.StringIO()
    w = out.write
    w("-- PKDD'99 Financial (Berka) data, generated by db/financial/build_financial.py. Do not edit.\n")
    w("SET client_encoding = 'UTF8';\n")
    w(f"COMMENT ON DATABASE financial IS {literal(DATABASE_COMMENT)};\n\n")

    for table, columns, pk, _fks, table_comment, column_comments in TABLES:
        cols = ",\n    ".join(f"{q(name)} {dtype}" for name, dtype in columns)
        w(f"CREATE TABLE {q(table)} (\n    {cols},\n    PRIMARY KEY ({q(pk)})\n);\n")
        w(f"COMMENT ON TABLE {q(table)} IS {literal(table_comment)};\n")
        for column, comment in column_comments.items():
            w(f"COMMENT ON COLUMN {q(table)}.{q(column)} IS {literal(comment)};\n")

        print(f"downloading {table}", file=sys.stderr)
        rows = [{k.lower(): v for k, v in row.items()} for row in pq.read_table(io.BytesIO(download(table))).to_pylist()]
        names = [name for name, _ in columns]
        w(f"\nCOPY {q(table)} ({', '.join(q(n) for n in names)}) FROM stdin;\n")
        for row in rows:
            w("\t".join(copy_value(row[n]) for n in names) + "\n")
        w("\\.\n\n")

    for table, _columns, _pk, fks, _tc, _cc in TABLES:
        for column, ref_table, ref_column in fks:
            w(
                f"ALTER TABLE {q(table)} ADD FOREIGN KEY ({q(column)}) "
                f"REFERENCES {q(ref_table)} ({q(ref_column)});\n"
            )
            w(f"CREATE INDEX ON {q(table)} ({q(column)});\n")
    w("ANALYZE;\n")

    with gzip.open(OUT, "wt", encoding="utf-8") as fh:
        fh.write(out.getvalue())
    print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB)", file=sys.stderr)


if __name__ == "__main__":
    main()
