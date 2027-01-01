"use client";

import { Button } from "@/components/ui/button";
import type { PendingRequest } from "@/lib/development";

export function PendingList({ requests, onOpen }: { requests: PendingRequest[]; onOpen: (id: string) => void }) {
  return <div className="space-y-1">
    {requests.map((item) => <Button key={item.id} variant="outline" size="sm" className="w-full justify-start"
      onClick={() => onOpen(item.thread_id)}>
      <span className="min-w-0 truncate">{item.workspace || item.thread_id}</span>
      <span className="ml-auto text-xs">{item.kind === "approval" ? "승인 필요" : "답변 필요"}</span>
    </Button>)}
    {!requests.length && <p className="text-sm text-muted-foreground">입력을 기다리는 작업이 없습니다.</p>}
  </div>;
}
