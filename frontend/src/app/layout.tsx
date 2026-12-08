import type { Metadata, Viewport } from "next";
import Script from "next/script";
import "./globals.css";

export const metadata: Metadata = {
  title: "RawTTS Studio",
  description:
    "Multi-tenant Taiwanese Mandarin & code-switching voice cloning and TTS studio.",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const uxbrEnabled = process.env.NEXT_PUBLIC_UXBR_ENABLED !== "false";
  const uxbrOrigin =
    process.env.NEXT_PUBLIC_UXBR_ORIGIN ?? "https://cms.thesmart.cc";
  const uxbrProject =
    process.env.NEXT_PUBLIC_UXBR_PROJECT ??
    "6c7cccb888a0f24a85d8ff7eda46b62d9e7e6f88";

  return (
    <html lang="zh-Hant">
      <body>
        {children}
        {uxbrEnabled && (
          <Script
            src={`${uxbrOrigin}/feedback/overlay.js`}
            data-project={uxbrProject}
            data-visibility="paired-only"
            data-notify-default="true"
            strategy="afterInteractive"
          />
        )}
      </body>
    </html>
  );
}
