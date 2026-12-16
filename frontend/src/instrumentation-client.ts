import { warmScreen } from "./lib/resource";

// Use the preloaded session to gate reads before hydration. Early and mounted readers
// share one in-memory resource per URL, including the low-priority research preload.
if (location.pathname !== "/logs") void warmScreen(location.pathname);
