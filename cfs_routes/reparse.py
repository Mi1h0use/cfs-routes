"""
Re-parse cycles from their stored PDF (airac_cycle_pdfs), replacing their routes.

    python -m cfs_routes.reparse --cycle 2611 [--cycle 2609 ...]
    python -m cfs_routes.reparse --all
    python -m cfs_routes.reparse --all --dry-run   # show what would change, write nothing

Each cycle is replaced in its own transaction. Cycles without a stored PDF are skipped.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from collections import Counter

from sqlalchemy import select

from cfs_routes.config import settings
from cfs_routes.database import AsyncSessionLocal, engine
from cfs_routes.ingest import parse_pdf, store_parsed_cycle
from cfs_routes.models import AiracCycle, AiracCyclePdf, MandatoryRoute

logger = logging.getLogger("cfs_routes.reparse")

KEY_FIELDS = ("fir_code", "airport", "altitude", "direction_type", "direction",
              "destination", "limitations", "procedure", "route")


def _key(r) -> tuple:
    return tuple(getattr(r, f) or "" for f in KEY_FIELDS)


async def reparse(idents: list[str] | None, dry_run: bool) -> int:
    async with AsyncSessionLocal() as db:
        query = select(AiracCycle).order_by(AiracCycle.cycle_ident)
        if idents is not None:
            query = query.where(AiracCycle.cycle_ident.in_(idents))
        cycles = (await db.execute(query)).scalars().all()

        missing = set(idents or []) - {c.cycle_ident for c in cycles}
        for ident in sorted(missing):
            logger.error("Cycle %s: not in the database", ident)

        for cycle in cycles:
            stored = (await db.execute(
                select(AiracCyclePdf).where(AiracCyclePdf.cycle_id == cycle.id)
            )).scalar_one_or_none()
            if stored is None:
                logger.info("Cycle %s: no stored PDF, skipping", cycle.cycle_ident)
                continue

            sections = await parse_pdf(stored.pdf_data, cycle.cycle_ident)
            old = Counter(_key(r) for r in (await db.execute(
                select(MandatoryRoute).where(MandatoryRoute.cycle_id == cycle.id)
            )).scalars())
            new = Counter(_key(r) for s in sections for r in s.routes)
            removed, added = old - new, new - old
            logger.info(
                "Cycle %s: %d -> %d routes (%d removed, %d added)",
                cycle.cycle_ident, sum(old.values()), sum(new.values()),
                sum(removed.values()), sum(added.values()),
            )
            if dry_run:
                for k in sorted(removed.elements()):
                    print("-", " | ".join(k))
                for k in sorted(added.elements()):
                    print("+", " | ".join(k))
                continue

            try:
                await store_parsed_cycle(db, cycle, sections)
            except Exception:
                await db.rollback()
                logger.exception("Cycle %s: failed to store, previous routes kept", cycle.cycle_ident)
                return 1

    return 1 if missing else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--cycle", action="append", metavar="YYNN", help="cycle ident (repeatable)")
    target.add_argument("--all", action="store_true", help="every cycle with a stored PDF")
    parser.add_argument("--dry-run", action="store_true", help="print the route diff, write nothing")
    args = parser.parse_args()

    logging.basicConfig(level=settings.log_level, format="%(levelname)s %(name)s: %(message)s")

    async def run() -> int:
        try:
            return await reparse(None if args.all else args.cycle, args.dry_run)
        finally:
            await engine.dispose()

    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
