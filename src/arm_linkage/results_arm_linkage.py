"""Run deterministic protocol-to-results arm linkage on a CTG Safety database."""

from __future__ import annotations

import argparse

from src.common import connect_db
from src.terminology.strict_mapping_and_linkage import DERIVED_SCHEMA, link_arms


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True, help="SQLite database to update")
    args = parser.parse_args()
    connection = connect_db(args.database)
    connection.executescript(DERIVED_SCHEMA)
    link_arms(connection)
    counts = dict(connection.execute(
        "SELECT link_status, COUNT(*) FROM arm_links GROUP BY link_status"
    ))
    connection.close()
    print(counts)


if __name__ == "__main__":
    main()
