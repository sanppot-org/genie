"use client";

import { ChevronDown, ChevronUp } from "lucide-react";
import { useDeferredValue, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import type { ShareholderClassification, ShareholderScreeningRow } from "@/lib/types";
import { useShareholderScreening } from "@/lib/use-shareholder-screening";
import { formatNumber, formatPercent } from "@/lib/utils";

const TABS: readonly ShareholderClassification[] = ["통과", "탈락", "데이터 부족"];

type SortKey =
  | "score"
  | "dps_cagr"
  | "eps_cagr"
  | "roe_avg_5y"
  | "shareholder_return_ratio_5y"
  | "per_vs_5y_avg"
  | "market_cap";

type PassColumn = { key: SortKey; label: string };

const PASS_COLUMNS: readonly PassColumn[] = [
  { key: "score", label: "점수" },
  { key: "dps_cagr", label: "DPS CAGR" },
  { key: "eps_cagr", label: "EPS CAGR" },
  { key: "roe_avg_5y", label: "ROE 5년" },
  { key: "shareholder_return_ratio_5y", label: "환원율 5년" },
  { key: "per_vs_5y_avg", label: "PER/5년평균" },
  { key: "market_cap", label: "시가총액" },
];

function sortValue(row: ShareholderScreeningRow, key: SortKey): number | null {
  const v = key === "score" ? row.score : key === "market_cap" ? row.market_cap : row.metrics[key];
  return v === undefined || v === null || !Number.isFinite(v) ? null : v;
}

function ratioPercent(v: number | null | undefined): string {
  return formatPercent(v === null || v === undefined ? null : v * 100, 1);
}

// 시가총액(원) → 억 원, 1조 이상이면 조 1자리
function formatMarketCap(won: number | null): string {
  if (won === null || !Number.isFinite(won)) return "—";
  const eok = won / 1e8;
  if (eok >= 10000) return `${formatNumber(eok / 10000, 1)}조`;
  return `${formatNumber(Math.round(eok), 0)}억`;
}

function errorMessage(error: unknown): string {
  return error instanceof ApiError ? `조회에 실패했습니다 (HTTP ${error.status}).` : "조회에 실패했습니다.";
}

function StockCell({ row }: { row: ShareholderScreeningRow }) {
  return (
    <div>
      <div className="flex items-center gap-1.5 font-medium">
        {row.name}
        {row.is_financial && (
          <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-normal text-muted-foreground">
            금융
          </span>
        )}
      </div>
      <div className="font-mono text-xs text-muted-foreground">{row.code}</div>
    </div>
  );
}

export default function ShareholderReturnPage() {
  const query = useShareholderScreening();
  const data = query.data;

  const [tab, setTab] = useState<ShareholderClassification>("통과");
  const [q, setQ] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("score");
  const [order, setOrder] = useState<"asc" | "desc">("desc");

  const deferredQ = useDeferredValue(q);

  // 점수 순위: 전체 통과 목록 기준으로 한 번만 계산 (data.rows는 점수 내림차순이지만 정렬을 가정하지 않는다)
  const rankByCode = useMemo(() => {
    const passed = (data?.rows ?? [])
      .filter((r) => r.classification === "통과")
      .sort((a, b) => (sortValue(b, "score") ?? -Infinity) - (sortValue(a, "score") ?? -Infinity));
    return new Map(passed.map((r, i) => [r.code, i + 1]));
  }, [data]);

  const rows = useMemo(() => {
    if (!data) return [];
    const needle = deferredQ.trim().toLowerCase();
    const filtered = data.rows.filter(
      (r) =>
        r.classification === tab &&
        (!needle || r.name.toLowerCase().includes(needle) || r.code.toLowerCase().includes(needle)),
    );
    if (tab !== "통과") return filtered;
    const dir = order === "desc" ? -1 : 1;
    return [...filtered].sort((a, b) => {
      const av = sortValue(a, sortKey);
      const bv = sortValue(b, sortKey);
      if (av === null && bv === null) return 0;
      if (av === null) return 1;
      if (bv === null) return -1;
      return (av - bv) * dir;
    });
  }, [data, tab, deferredQ, sortKey, order]);

  function handleHeaderClick(key: SortKey) {
    if (key === sortKey) {
      setOrder((o) => (o === "desc" ? "asc" : "desc"));
    } else {
      setSortKey(key);
      setOrder("desc");
    }
  }

  const isPass = tab === "통과";
  const colSpan = isPass ? 2 + PASS_COLUMNS.length : 4;

  return (
    <main className="mx-auto w-full max-w-6xl space-y-6 p-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">주주환원 스크리너</h1>
        {data && (
          <p className="text-sm text-muted-foreground">
            기준 사업연도 <span className="font-mono">{data.as_of_year}</span> · 시세 기준일{" "}
            <span className="font-mono">{data.snapshot_date ?? "없음"}</span> · 계산 시각{" "}
            <span className="font-mono">{new Date(data.computed_at).toLocaleString("ko-KR")}</span>
          </p>
        )}
      </header>

      {!data && query.isFetching && (
        <p className="text-sm text-muted-foreground">
          스크리닝 계산 중… (첫 계산은 수십 초 걸릴 수 있습니다)
        </p>
      )}

      {query.isError && !query.isFetching && (
        <div className="space-y-2 text-sm text-destructive">
          <p>{errorMessage(query.error)} 잠시 후 다시 시도해 주세요.</p>
          <Button size="sm" variant="outline" onClick={() => query.refetch()}>
            다시 시도
          </Button>
        </div>
      )}

      {data && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            {TABS.map((t) => (
              <Button
                key={t}
                size="sm"
                variant={tab === t ? "default" : "outline"}
                onClick={() => setTab(t)}
              >
                {t} {data.counts[t] ?? 0}
              </Button>
            ))}
            <Input
              type="search"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="종목명·코드 검색"
              className="ml-auto h-8 w-44"
            />
          </div>

          <section className="rounded-lg border border-border">
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-sm">
                <thead>
                  <tr className="border-b border-border bg-muted/30 text-muted-foreground">
                    {isPass ? (
                      <>
                        <th className="px-3 py-2 text-right font-medium">#</th>
                        <th className="px-3 py-2 text-left font-medium">종목</th>
                        {PASS_COLUMNS.map((c) => (
                          <th key={c.key} className="px-3 py-2 text-right font-medium">
                            <button
                              type="button"
                              onClick={() => handleHeaderClick(c.key)}
                              className="inline-flex items-center gap-1 rounded hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            >
                              {c.label}
                              {sortKey === c.key &&
                                (order === "desc" ? (
                                  <ChevronDown className="h-3 w-3" />
                                ) : (
                                  <ChevronUp className="h-3 w-3" />
                                ))}
                            </button>
                          </th>
                        ))}
                      </>
                    ) : (
                      <>
                        <th className="px-3 py-2 text-left font-medium">종목</th>
                        <th className="px-3 py-2 text-left font-medium">업종</th>
                        <th className="px-3 py-2 text-right font-medium">시가총액</th>
                        <th className="px-3 py-2 text-left font-medium">사유</th>
                      </>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {rows.length === 0 && (
                    <tr>
                      <td colSpan={colSpan} className="px-3 py-6 text-center text-muted-foreground">
                        해당하는 종목이 없습니다.
                      </td>
                    </tr>
                  )}
                  {rows.map((row) =>
                    isPass ? (
                      <tr key={row.code} className="border-b border-border last:border-0 hover:bg-muted/40">
                        <td className="px-3 py-2 text-right tabular-nums text-muted-foreground">{rankByCode.get(row.code)}</td>
                        <td className="px-3 py-2">
                          <StockCell row={row} />
                        </td>
                        <td className="px-3 py-2 text-right font-semibold tabular-nums">
                          {formatNumber(row.score, 1)}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums">{ratioPercent(row.metrics.dps_cagr)}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{ratioPercent(row.metrics.eps_cagr)}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{ratioPercent(row.metrics.roe_avg_5y)}</td>
                        <td className="px-3 py-2 text-right tabular-nums">
                          {ratioPercent(row.metrics.shareholder_return_ratio_5y)}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums">
                          {formatNumber(row.metrics.per_vs_5y_avg, 2)}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums">{formatMarketCap(row.market_cap)}</td>
                      </tr>
                    ) : (
                      <tr key={row.code} className="border-b border-border last:border-0 hover:bg-muted/40">
                        <td className="px-3 py-2">
                          <StockCell row={row} />
                        </td>
                        <td className="px-3 py-2 text-muted-foreground">{row.sector ?? "—"}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{formatMarketCap(row.market_cap)}</td>
                        <td className="whitespace-normal break-words px-3 py-2">{row.reason}</td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </main>
  );
}
