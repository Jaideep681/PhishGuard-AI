
"""
PHISHGUARD AI
REFERENCE DATA FEATURE EXTRACTOR

Extracts:
- TLDLegitimateProb
- URLCharProb
- URLSimilarityIndex

These are provisional statistical estimates, not confirmed
reproductions of the original PhiUSIIL formulas.
"""

import os
import math
import re
from pathlib import Path
from collections import Counter
from difflib import SequenceMatcher
from urllib.parse import urlsplit

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / "Credentials.env", override=False)


def build_database_url():
    raw_url = os.getenv("DATABASE_URL") or os.getenv("MYSQL_URL")

    if raw_url:
        parsed_url = make_url(raw_url)

        if parsed_url.drivername in ("mysql", "mysql+pymysql"):
            parsed_url = parsed_url.set(
                drivername="mysql+mysqlconnector"
            )

        return parsed_url

    user = os.getenv("DB_USER")
    password = os.getenv("DB_PASSWORD")

    if not user or password is None:
        raise RuntimeError(
            "Set DATABASE_URL/MYSQL_URL or DB_USER and DB_PASSWORD."
        )

    return URL.create(
        "mysql+mysqlconnector",
        username=user,
        password=password,
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=os.getenv("DB_NAME", "phishing_database"),
    )


def get_engine():
    return create_engine(
        build_database_url(),
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=1,
        max_overflow=1,
        connect_args={"connection_timeout": 10},
    )


def get_table_name():
    table_name = os.getenv("DB_TABLE", "phishing_dataset")

    # Only allow a simple SQL table identifier.
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError("Invalid DB_TABLE name.")

    return table_name


class ReferenceDataExtractor:

    def __init__(self, legitimate_label, sample_size=5000):
        self.legitimate_label = legitimate_label
        self.sample_size = sample_size

        self.legitimate_urls = []
        self.reference_urls = []
        self.tld_counts = Counter()
        self.tld_total = Counter()
        self.char_counts = Counter()
        self.total_chars = 0

        self._load_reference_data()

    def _load_reference_data(self):
        table_name = get_table_name()
        engine = get_engine()

        query = text(
            f"""
            SELECT URL, label
            FROM `{table_name}`
            WHERE URL IS NOT NULL
            """
        )

        try:
            # Load only the required columns.
            df = pd.read_sql(query, engine)

        finally:
            engine.dispose()

        if not {"URL", "label"}.issubset(df.columns):
            raise ValueError(
                "Dataset must contain URL and label columns."
            )

        legitimate = df[
            df["label"] == self.legitimate_label
        ].dropna(subset=["URL"])

        if legitimate.empty:
            raise ValueError("No legitimate URL records found.")

        self.legitimate_urls = (
            legitimate["URL"].astype(str).tolist()
        )

        self.reference_urls = self.legitimate_urls[
            :self.sample_size
        ]

        for url in self.legitimate_urls:
            tld = self.get_tld(url)

            if tld:
                self.tld_counts[tld] += 1

        for url in df["URL"].dropna().astype(str):
            tld = self.get_tld(url)

            if tld:
                self.tld_total[tld] += 1

        for url in self.legitimate_urls:
            for char in url.lower():
                self.char_counts[char] += 1

        self.total_chars = sum(self.char_counts.values())

        print("Reference dataset loaded successfully.")
        print("Legitimate URLs:", len(self.legitimate_urls))
        print("Similarity sample:", len(self.reference_urls))

    @staticmethod
    def get_tld(url):
        try:
            value = url if "://" in url else "https://" + url
            hostname = urlsplit(value).hostname

            if hostname:
                return hostname.lower().rstrip(".").split(".")[-1]

        except ValueError:
            pass

        return None

    @staticmethod
    def normalize_url(url):
        return url.strip().lower()

    def tld_legitimate_probability(self, url):
        tld = self.get_tld(url)

        if not tld or self.tld_total[tld] == 0:
            return 0.0

        probability = (
            self.tld_counts[tld] / self.tld_total[tld]
        ) * 100

        return round(probability, 4)

    def url_character_probability(self, url):
        if not self.total_chars:
            return 0.0

        value = self.normalize_url(url)

        probabilities = [
            self.char_counts[char] / self.total_chars
            for char in value
            if self.char_counts[char] > 0
        ]

        if not probabilities:
            return 0.0

        score = math.exp(
            sum(math.log(p) for p in probabilities)
            / len(probabilities)
        )

        return round(score * 100, 4)

    def url_similarity_index(self, url):
        target = self.normalize_url(url)

        if not target:
            return 0.0

        best_score = 0.0

        for reference in self.reference_urls:
            score = SequenceMatcher(
                None,
                target,
                self.normalize_url(reference),
            ).ratio()

            best_score = max(best_score, score)

        return round(best_score * 100, 4)

    def extract(self, url):
        return {
            "TLDLegitimateProb": self.tld_legitimate_probability(url),
            "URLCharProb": self.url_character_probability(url),
            "URLSimilarityIndex": self.url_similarity_index(url),
        }


if __name__ == "__main__":
    try:
        extractor = ReferenceDataExtractor(legitimate_label=1)

        test_url = input("Enter URL: ").strip()
        result = extractor.extract(test_url)

        print("\nREFERENCE DATA FEATURES")
        print("=" * 40)

        for name, value in result.items():
            print(f"{name}: {value}")

        print("\nTotal reference features:", len(result))

    except Exception as error:
        print("Error:", error)
