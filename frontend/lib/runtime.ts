export function getApiBase() {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "");
  if (configured) {
    return configured;
  }

  if (typeof window !== "undefined") {
    const { hostname, protocol } = window.location;
    if (hostname === "127.0.0.1" || hostname === "localhost") {
      return `${protocol}//${hostname}:8000`;
    }
    return "";
  }

  return "http://127.0.0.1:8000";
}

export function getWsBase() {
  const apiBase = getApiBase();
  if (apiBase) {
    return apiBase.replace(/^http/, "ws");
  }

  if (typeof window !== "undefined") {
    return window.location.origin.replace(/^http/, "ws");
  }

  return "ws://127.0.0.1:8000";
}

function isNetworkFailure(message: string) {
  return /failed to fetch|networkerror|load failed|fetch failed/i.test(message);
}

export function formatApiError(error: unknown, fallback: string, apiBase = getApiBase()) {
  if (error instanceof Error && error.message && !isNetworkFailure(error.message)) {
    return error.message;
  }

  const target = apiBase || "the current site origin";
  if (/127\.0\.0\.1:8000|localhost:8000/i.test(target)) {
    return `${fallback} The backend API is unreachable at ${target}. Start FastAPI with ./.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 or set NEXT_PUBLIC_API_BASE_URL.`;
  }

  return `${fallback} The backend API is unreachable at ${target}. Check NEXT_PUBLIC_API_BASE_URL or your reverse-proxy setup.`;
}
