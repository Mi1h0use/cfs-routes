"""
Ingest pipeline: fetch PDF → parse → store in DB.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cfs_routes.airac import CfsCycle
from cfs_routes.config import settings
from cfs_routes.fetcher import extract_pages_from_pdf, fetch_pdf, pdf_url_for_date
from cfs_routes.models import AiracCycle, AiracCyclePdf, CycleStatus, MandatoryRoute
from cfs_routes.parser import FirSection, find_suspicious_routes, parse_pdf_pages

logger = logging.getLogger(__name__)


async def ensure_cycle(db: AsyncSession, cfs: CfsCycle) -> AiracCycle | None:
    """
    Ensure the given CFS cycle exists in the DB and is ingested.
    Creates the record if absent (only when PDF_BASE_URL is configured), then
    fetches and parses if not yet done. Returns None if the cycle is not in DB
    and cannot be fetched.
    """
    result = await db.execute(
        select(AiracCycle).where(AiracCycle.cycle_ident == cfs.ident)
    )
    cycle = result.scalar_one_or_none()

    if cycle is None:
        if not settings.pdf_base_url:
            logger.debug("Cycle %s not in DB and PDF_BASE_URL not set, skipping", cfs.ident)
            return None
        url = pdf_url_for_date(cfs.effective)
        cycle = AiracCycle(
            cycle_ident=cfs.ident,
            effective_date=cfs.effective,
            expiry_date=cfs.expiry,
            pdf_url=url,
            status=CycleStatus.pending,
        )
        db.add(cycle)
        await db.commit()
        await db.refresh(cycle)

    if cycle.status not in (CycleStatus.parsed,):
        await fetch_and_parse_cycle(db, cycle)

    return cycle


async def fetch_and_parse_cycle(db: AsyncSession, cycle: AiracCycle) -> None:
    """Fetch the PDF (or use stored airac_cycle_pdfs row) and parse it into the DB."""
    stored_result = await db.execute(select(AiracCyclePdf).where(AiracCyclePdf.cycle_id == cycle.id))
    stored = stored_result.scalar_one_or_none()
    # Get PDF
    # Priority 1: manually inserted PDFs
    if stored is not None:
        logger.info("Cycle %s: using stored pdf_data, skipping fetch", cycle.cycle_ident)
        pdf_bytes = stored.pdf_data
        cycle.fetched_at = datetime.now(timezone.utc)
        cycle.status = CycleStatus.fetched
        await db.commit()
    elif not settings.pdf_base_url:
        logger.error(
            "Cycle %s: no stored pdf_data and PDF_BASE_URL is not configured", cycle.cycle_ident
        )
        cycle.status = CycleStatus.failed
        cycle.error_message = "No stored pdf_data and PDF_BASE_URL is not configured"
        await db.commit()
        return
    # Priority 2: fetch from online resource
    else:
        try:
            pdf_bytes = await fetch_pdf(cycle.effective_date)
            if settings.save_pdfs:
                db.add(AiracCyclePdf(cycle_id=cycle.id, pdf_data=pdf_bytes))
            cycle.fetched_at = datetime.now(timezone.utc)
            cycle.status = CycleStatus.fetched
            await db.commit()
        except Exception as exc:
            await db.rollback()
            await db.refresh(cycle)
            logger.error("Failed to fetch PDF for cycle %s: %s", cycle.cycle_ident, exc)
            cycle.status = CycleStatus.failed
            cycle.error_message = str(exc)
            await db.commit()
            return

    # Parse
    try:
        sections = await parse_pdf(pdf_bytes, cycle.cycle_ident)
        await store_parsed_cycle(db, cycle, sections)
    except Exception as exc:
        await db.rollback()
        await db.refresh(cycle)
        logger.error("Failed to parse PDF for cycle %s: %s", cycle.cycle_ident, exc)
        cycle.status = CycleStatus.failed
        cycle.error_message = str(exc)
        await db.commit()


async def parse_pdf(pdf_bytes: bytes, cycle_ident: str) -> list[FirSection]:
    """Extract and parse a CFS PDF, logging any rows that look mis-parsed."""
    pages = await extract_pages_from_pdf(pdf_bytes)
    sections = await asyncio.to_thread(parse_pdf_pages, pages)
    warnings = find_suspicious_routes(sections)
    for w in warnings:
        logger.warning("Cycle %s: %s", cycle_ident, w)
    total_routes = sum(len(s.routes) for s in sections)
    logger.info(
        "Cycle %s: parsed %d routes, %d parser warning(s)", cycle_ident, total_routes, len(warnings)
    )
    return sections


async def store_parsed_cycle(db: AsyncSession, cycle: AiracCycle, sections: list[FirSection]) -> None:
    """Replace the cycle's routes and mark it parsed, in a single transaction."""
    await _store_sections(db, cycle, sections)
    cycle.parsed_at = datetime.now(timezone.utc)
    cycle.status = CycleStatus.parsed
    cycle.error_message = None
    await db.commit()


async def _store_sections(db: AsyncSession, cycle: AiracCycle, sections: list[FirSection]) -> None:
    """Stage the parsed routes, replacing any existing data for this cycle. Does not commit."""
    from sqlalchemy import delete

    await db.execute(
        delete(MandatoryRoute).where(MandatoryRoute.cycle_id == cycle.id)
    )

    for sec in sections:
        for r in sec.routes:
            route_rec = MandatoryRoute(
                cycle_id=cycle.id,
                fir_code=r.fir_code,
                airport=r.airport,
                altitude=r.altitude,
                direction_type=r.direction_type,
                direction=r.direction or "",
                destination=r.destination,
                limitations=r.limitations,
                procedure=r.procedure,
                route=r.route,
                raw_line=r.raw_line,
            )
            db.add(route_rec)
