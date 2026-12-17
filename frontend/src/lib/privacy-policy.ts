// The AI data policy page (docs/spec.md "7. AI data policy page"). The text is the user-facing part
// of docs/ai-data-policy.md, which stays the source: a test checks every line against it.
import type { AnalyzerName } from "@/lib/methodology";

export const PRIVACY_TITLE = "AI data policy";
export const PRIVACY_UPDATED = "Last updated: 2026-11-17.";
export const PRIVACY_INTRO =
  "Where Anti-Scope Creep sends contract text for analysis, what is kept there, and what the application stores.";

export interface PolicySection {
  heading: string;
  paragraphs?: readonly string[];
  bullets?: readonly string[];
}

const LOCAL: PolicySection = {
  heading: "In short: the model on our own server",
  bullets: [
    "To analyze a contract, its text is processed by an AI model that runs on the project's own server. It is not sent to a third-party AI provider.",
    "Party names and contact details are still replaced with placeholders where detected, as below. This is not anonymization.",
    "The application stores the extracted contract text and the results in your account until you delete the contract. The original file is never stored.",
  ],
};

const GROQ: PolicySection = {
  heading: "In short: Groq",
  bullets: [
    "To analyze a contract, its text is sent to Groq, a third-party AI provider.",
    "Before it is sent, party and signatory names, contact details, bank details, registration and tax IDs, and labelled addresses are replaced with placeholders where they are detected. Detection is rule-based and can miss values. This is not anonymization.",
    "Zero Data Retention is enabled for the project's Groq organization: Groq does not retain the inputs and outputs of these requests.",
    "The application stores the extracted contract text and the results in your account until you delete the contract. The original file is never stored.",
    "Anti-Scope Creep does not use contract text to train models.",
  ],
};

const STORED: PolicySection = {
  heading: "What the application stores",
  bullets: [
    "Only you can see your contracts.",
    "Application logs contain no contract text, prompts or model output: only statuses, timings, token counts, and the category and reason of a dropped finding.",
    "No third-party analytics service, no cookies, no IP addresses.",
  ],
};

const PSEUDONYMIZATION: PolicySection = {
  heading: "Placeholders",
  paragraphs: [
    "Not replaced, because the risk assessment depends on them: monetary amounts, payment periods, durations, dates, percentages and liability caps. The wording of the clauses themselves is also sent as written.",
    "Anything missed reaches the model as written",
    "The placeholder mapping exists only in memory while the analysis runs. It is used to put the original values back into the findings and the email, and is then discarded. It is never stored, logged or attached to traces.",
  ],
};

const ACCURACY: PolicySection = {
  heading: "Accuracy",
  paragraphs: [
    "Automated analysis can miss risks or flag them incorrectly. Every quoted clause is checked against your contract text, and findings whose quote cannot be found are dropped. The result is not legal advice.",
  ],
};

/** The sections for the analyzer of this build; the stub sends nothing anywhere, so it has no provider part. */
export function policySections(analyzer: AnalyzerName): readonly PolicySection[] {
  if (analyzer === "stub") return [STORED, ACCURACY];
  return [analyzer === "groq" ? GROQ : LOCAL, PSEUDONYMIZATION, STORED, ACCURACY];
}
