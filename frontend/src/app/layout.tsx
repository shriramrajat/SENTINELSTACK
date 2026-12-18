import type { Metadata } from "next";
import "./globals.css";
import { Providers } from "@/components/layout/Providers";
import { ConsoleShell } from "@/components/layout/ConsoleShell";

export const metadata: Metadata = {
  title: "SentinelStack Console — API Gateway Control & Observability",
  description: "Enterprise API gateway control plane, upstream resilience, and traffic observability.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body>
        <Providers>
          <ConsoleShell>{children}</ConsoleShell>
        </Providers>
      </body>
    </html>
  );
}
