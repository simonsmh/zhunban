import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async headers() {
    return [
      {
        source: "/sw.js",
        headers: [
          {
            key: "Cache-Control",
            value: "no-cache, no-store, must-revalidate",
          },
          {
            key: "Service-Worker-Allowed",
            value: "/",
          },
        ],
      },
      {
        source: "/manifest.webmanifest",
        headers: [
          {
            key: "Cache-Control",
            value: "no-cache, must-revalidate",
          },
        ],
      },
    ];
  },
  async rewrites() {
    // Keep the HttpOnly workspace cookie first-party on Vercel, even with a separate FastAPI host.
    const target = (process.env.API_PROXY_TARGET || process.env.NEXT_PUBLIC_API_BASE_URL ||
      "http://127.0.0.1:8000").replace(/\/+$/, "");
    return [
      { source: "/api/:path*", destination: `${target}/api/:path*` },
      { source: "/ws", destination: `${target}/ws` },
    ];
  },
};

export default nextConfig;
