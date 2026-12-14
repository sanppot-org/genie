"""스크리닝 오케스트레이션 — 회사별 adjust → compute_metrics → evaluate, 통과 종목만 점수화."""

from dataclasses import replace

from src.service.shareholder_screener.adjust import adjust
from src.service.shareholder_screener.config import ScreenerConfig
from src.service.shareholder_screener.criteria import evaluate
from src.service.shareholder_screener.metrics import compute_metrics
from src.service.shareholder_screener.models import CompanyData, CompanyResult, ScreenResult
from src.service.shareholder_screener.provider import DataProvider
from src.service.shareholder_screener.scoring import score


class ShareholderScreenerService:
    def __init__(self, provider: DataProvider, cfg: ScreenerConfig) -> None:
        self._provider = provider
        self._cfg = cfg

    def screen(self, universe: list[str] | None, as_of_year: int, years: int) -> ScreenResult:
        companies = sorted(self._provider.load(universe, as_of_year, years), key=lambda c: c.code)
        snapshots = self._provider.market_snapshot([c.code for c in companies])

        results: list[CompanyResult] = []
        for company in companies:
            snapshot = snapshots.get(company.code)
            adjusted, adjust_flags = adjust(company, self._cfg.split_detection_band)
            latest_year, metrics, metric_flags = compute_metrics(company, adjusted, snapshot, as_of_year, years, self._cfg)
            outcomes, classification, reason = evaluate(company, metrics, snapshot, self._cfg)
            results.append(
                CompanyResult(
                    company=company, adjusted=adjusted, latest_year=latest_year, metrics=metrics, outcomes=outcomes,
                    classification=classification, reason_text=reason, score=None,
                    flags=self._flags(company, adjust_flags, metric_flags, has_snapshot=snapshot is not None),
                    market_cap=None if snapshot is None else snapshot.market_cap,
                )
            )

        scores = score([(r.company.code, r.metrics) for r in results if r.classification == "통과"], self._cfg.scoring.weights)
        rows = tuple(replace(r, score=scores.get(r.company.code)) if r.classification == "통과" else r for r in results)
        snapshot_date = next((s.as_of for s in snapshots.values()), None)
        return ScreenResult(rows=rows, as_of_year=as_of_year, years=years, snapshot_date=snapshot_date)

    @staticmethod
    def _flags(company: CompanyData, adjust_flags: list[str], metric_flags: list[str], has_snapshot: bool) -> tuple[str, ...]:
        record_flags = [f"{r.fiscal_year}: {f}" for r in sorted(company.records, key=lambda r: r.fiscal_year) for f in r.flags]
        tail = [*(["금융업"] if company.is_financial else []), *(["리츠"] if company.is_reit else []), *([] if has_snapshot else ["시세 없음"])]
        return tuple(dict.fromkeys([*record_flags, *adjust_flags, *metric_flags, *tail]))
