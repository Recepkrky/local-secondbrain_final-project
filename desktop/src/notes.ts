import { useEffect, useState } from "react";
import { request } from "./backend";

export type NoteCategory = "Research" | "Meetings" | "Ideas";
export interface Note {
  id: string;
  title: string;
  format: "md" | "txt";
  category: NoteCategory;
  pinned: boolean;
  body: string;
  takeaways: string[];
  source: string;
  updated: string;
  version: string;
}

export function useNoteCount() {
  const [count, setCount] = useState<number | string>("—");
  useEffect(() => {
    void request<{count: number}>("notes.count").then(r => setCount(r.count)).catch(() => setCount("—"));
  }, []);
  return count;
}
