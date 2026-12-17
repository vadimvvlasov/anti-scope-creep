import { createFileRoute, Link } from "@tanstack/react-router";
import { ShieldCheck } from "lucide-react";

import { AuthorBar, SiteFooter } from "@/components/site-chrome";
import { Button } from "@/components/ui/button";
import { ANALYZER } from "@/lib/methodology";
import {
  policySections,
  PRIVACY_INTRO,
  PRIVACY_TITLE,
  PRIVACY_UPDATED,
} from "@/lib/privacy-policy";

export const Route = createFileRoute("/privacy")({
  head: () => ({
    meta: [
      { title: `${PRIVACY_TITLE} — Anti-Scope Creep` },
      { name: "description", content: PRIVACY_INTRO },
    ],
  }),
  component: PrivacyPage,
});

/** Public page, open without signing in: header with a Log in link, the policy, the footer. */
function PrivacyPage() {
  return (
    <div className="flex min-h-screen flex-col bg-background">
      <header className="sticky top-0 z-20 border-b border-border bg-card/85 backdrop-blur">
        <AuthorBar />
        <div className="mx-auto flex h-16 max-w-6xl items-center gap-6 px-4">
          <Link to="/" className="flex items-center gap-2 font-display text-sm font-semibold">
            <ShieldCheck className="size-5 text-accent" />
            Anti-Scope Creep
          </Link>
          <Button asChild variant="ghost" size="sm" className="ml-auto">
            <Link to="/login" search={{ tab: "login" }}>
              Log in
            </Link>
          </Button>
        </div>
      </header>
      <main className="mx-auto w-full max-w-3xl flex-1 space-y-8 px-4 py-10">
        <div>
          <h1 className="font-display text-3xl font-semibold">{PRIVACY_TITLE}</h1>
          <p className="mt-3 text-muted-foreground">{PRIVACY_INTRO}</p>
          <p className="mt-1 text-sm text-muted-foreground">{PRIVACY_UPDATED}</p>
        </div>
        {policySections(ANALYZER).map((section) => (
          <section key={section.heading} className="space-y-3 text-sm leading-relaxed">
            <h2 className="font-display text-lg font-semibold">{section.heading}</h2>
            {section.paragraphs?.map((text) => (
              <p key={text}>{text}</p>
            ))}
            {section.bullets && (
              <ul className="list-disc space-y-1 pl-5">
                {section.bullets.map((text) => (
                  <li key={text}>{text}</li>
                ))}
              </ul>
            )}
          </section>
        ))}
      </main>
      <SiteFooter />
    </div>
  );
}
