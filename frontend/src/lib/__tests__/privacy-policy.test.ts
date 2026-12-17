import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { policySections, PRIVACY_UPDATED, PRIVACY_INTRO } from "@/lib/privacy-policy";

const read = (rel: string): string =>
  readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf8");

// Markdown markers and line breaks removed, so wrapped lines compare equal.
const flat = (text: string): string =>
  text
    .replace(/\*\*|`/g, "")
    .replace(/\s+/g, " ")
    .replace(/^- /gm, "")
    .trim();

const POLICY = flat(read("../../../../docs/ai-data-policy.md"));

describe("AI data policy page", () => {
  it("quotes docs/ai-data-policy.md verbatim, for every analyzer", () => {
    for (const analyzer of ["stub", "groq", "local"] as const) {
      for (const section of policySections(analyzer)) {
        for (const text of [...(section.paragraphs ?? []), ...(section.bullets ?? [])])
          expect(POLICY, text).toContain(flat(text));
      }
    }
  });

  it("states the update date and the purpose of the document", () => {
    expect(POLICY).toContain(PRIVACY_UPDATED);
    expect(POLICY).toContain(flat(PRIVACY_INTRO).replace(/\.$/, ""));
  });

  it("links to no source repository anywhere in the shipped frontend", () => {
    const root = fileURLToPath(new URL("../../../", import.meta.url));
    const files = readdirSync(root, { recursive: true, encoding: "utf8" })
      .filter((f) => /^(src|public)\//.test(f) && !/__tests__|\.test\.|samples\//.test(f))
      .filter((f) => statSync(join(root, f)).isFile() && /\.(tsx?|css|html|txt|json)$/.test(f));
    expect(files.length).toBeGreaterThan(20);
    for (const f of files)
      expect(readFileSync(join(root, f), "utf8"), f).not.toContain("github.com");
  });
});
