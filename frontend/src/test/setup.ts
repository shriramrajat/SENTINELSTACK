import "@testing-library/jest-dom/vitest";
import React from "react";
import { vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

vi.mock("recharts", () => {
  const MockContainer = ({ children }: { children?: React.ReactNode }) =>
    React.createElement("div", { "data-testid": "recharts-container" }, children);
  const Empty = () => null;
  return {
    ResponsiveContainer: MockContainer,
    AreaChart: MockContainer,
    BarChart: MockContainer,
    LineChart: MockContainer,
    Area: Empty,
    Bar: Empty,
    Line: Empty,
    XAxis: Empty,
    YAxis: Empty,
    CartesianGrid: Empty,
    Tooltip: Empty,
  };
});
