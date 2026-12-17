// Writes the security headers of the built site (issue #189), after `vite build`:
//   .output/public/_headers          Cloudflare Workers static assets
//   .output/security-headers.conf    nginx (compose), included by nginx.conf; not served
// The CSP depends on the build: connect-src is the backend origin (VITE_API_URL) and script-src holds
// the sha256 of every inline script in the built pages (the router's hydration and scroll-restore code).
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

export function inlineScriptHashes(html) {
  const hashes = [];
  for (const m of html.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)) {
    if (/\ssrc=/.test(m[1])) continue;
    hashes.push(`'sha256-${createHash("sha256").update(m[2]).digest("base64")}'`);
  }
  return hashes;
}

export function apiOrigin(apiUrl) {
  try {
    return new URL(apiUrl).origin;
  } catch {
    return "";
  }
}

export function buildCsp({ apiUrl, hashes }) {
  const connect = ["'self'", apiOrigin(apiUrl)].filter(Boolean).join(" ");
  return [
    "default-src 'self'",
    `script-src 'self' ${[...new Set(hashes)].sort().join(" ")}`.trim(),
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data: blob:",
    `connect-src ${connect}`,
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

export function headerList(csp) {
  return [
    ["Content-Security-Policy", csp],
    ["X-Content-Type-Options", "nosniff"],
    ["X-Frame-Options", "DENY"],
    ["Referrer-Policy", "strict-origin-when-cross-origin"],
  ];
}

export const toCloudflare = (headers) =>
  `/*\n${headers.map(([k, v]) => `  ${k}: ${v}`).join("\n")}\n`;

export const toNginx = (headers) =>
  headers.map(([k, v]) => `add_header ${k} "${v}" always;`).join("\n") + "\n";

function main() {
  const out = ".output";
  const pages = readdirSync(join(out, "public")).filter((f) => f.endsWith(".html"));
  const hashes = pages.flatMap((f) =>
    inlineScriptHashes(readFileSync(join(out, "public", f), "utf8")),
  );
  const apiUrl = process.env.VITE_API_URL || "http://localhost:8000";
  const headers = headerList(buildCsp({ apiUrl, hashes }));
  writeFileSync(join(out, "public", "_headers"), toCloudflare(headers));
  writeFileSync(join(out, "security-headers.conf"), toNginx(headers));
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) main();
