"use client";

import { useQuery } from "@tanstack/react-query";

import { apiGet } from "@/lib/api";
import type { GenieResponse, ShareholderScreeningResponse } from "@/lib/types";

export function useShareholderScreening() {
  return useQuery({
    queryKey: ["shareholder-screening"],
    queryFn: () =>
      apiGet<GenieResponse<ShareholderScreeningResponse>>("/api/screening/shareholder-return").then(
        (r) => r.data,
      ),
    staleTime: 30 * 60 * 1000,
    retry: 1,
    refetchOnWindowFocus: false,
  });
}
