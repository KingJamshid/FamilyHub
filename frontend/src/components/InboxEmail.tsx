import { useQuery } from "@tanstack/react-query";

import * as jarvis from "../services/jarvis";
import { ErrorText, Spinner } from "./ui";

/** The email behind a suggestion, read from Outlook when opened (never stored). */
export default function EmailPanel({ itemId }: { itemId: string }) {
  const email = useQuery({
    queryKey: ["inbox", "email", itemId],
    queryFn: () => jarvis.inboxEmail(itemId),
  });
  if (email.isPending) return <Spinner label="Opening the email…" />;
  if (!email.data) return <ErrorText error={email.error} />;
  const e = email.data;
  return (
    <div
      className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm"
      data-testid="inbox-email"
    >
      <p className="font-medium">{e.subject}</p>
      <p className="text-xs text-slate-500">
        From {e.sender}
        {e.to && ` · to ${e.to}`}
        {e.received_at && ` · ${new Date(e.received_at).toLocaleString()}`}
      </p>
      <div className="mt-2 max-h-96 overflow-y-auto whitespace-pre-wrap break-words">
        {e.body || "(no text)"}
      </div>
      <p className="mt-2 text-xs text-slate-500">
        {e.has_attachments && "Has attachments: open it in Outlook to see them. "}
        {e.link && (
          <a href={e.link} target="_blank" rel="noreferrer" className="text-indigo-600 underline">
            Open in Outlook
          </a>
        )}
      </p>
    </div>
  );
}
