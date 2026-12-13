
import { NextRequest, NextResponse } from "next/server";

const COOKIE_NAME = "caas_access_token";
const DEV_API_URL = "http://127.0.0.1:8000";
const MAX_RESPONSE_BYTES = 16 * 1024;
const REQUEST_TIMEOUT_MS = 10_000;

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const RESPONSE_HEADERS = {
  "Cache-Control": "private, no-store, max-age=0",
  Pragma: "no-cache",
  Vary: "Cookie",
  "X-Content-Type-Options": "nosniff",
};

function jsonResponse(body: object, status: number) {
  return NextResponse.json(body, {
    status,
    headers: RESPONSE_HEADERS,
  });
}

function clearSessionCookie(response: NextResponse) {
  response.cookies.set({
    name: COOKIE_NAME,
    value: "",
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: 0,
    expires: new Date(0),
  });
}

function notAuthenticated(clearCookie = false) {
  const response = jsonResponse(
    { authenticated: false, user: null },
    401,
  );

  if (clearCookie) {
    clearSessionCookie(response);
  }

  return response;
}

function getBackendUrl(): string | null {
  const configured =
    process.env.CAAS_API_BASE_URL ||
    (process.env.NODE_ENV === "development" ? DEV_API_URL : "");

  if (!configured) {
    return null;
  }

  try {
    const base = new URL(configured);

    if (
      !["http:", "https:"].includes(base.protocol) ||
      base.username ||
      base.password ||
      base.search ||
      base.hash
    ) {
      return null;
    }

    return new URL("/api/v1/auth/me", base).toString();
  } catch {
    return null;
  }
}

async function readBoundedJson(response: Response): Promise<unknown> {
  const contentLength = response.headers.get("content-length");

  if (contentLength !== null) {
    if (!/^\d+$/.test(contentLength)) {
      throw new Error("Invalid upstream content length.");
    }

    const declaredLength = Number(contentLength);

    if (
      !Number.isSafeInteger(declaredLength) ||
      declaredLength > MAX_RESPONSE_BYTES
    ) {
      throw new Error("Upstream response exceeds the allowed size.");
    }
  }

  if (!response.body) {
    throw new Error("Missing upstream response body.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const chunks: Uint8Array[] = [];
  let totalLength = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();

      if (done) {
        break;
      }

      totalLength += value.byteLength;

      if (totalLength > MAX_RESPONSE_BYTES) {
        await reader.cancel();
        throw new Error("Upstream response exceeds the allowed size.");
      }

      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  const combined = new Uint8Array(totalLength);
  let offset = 0;

  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }

  const text = decoder.decode(combined);

  return JSON.parse(text);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value)
  );
}

function validUser(
  value: unknown,
): value is {
  id: string;
  email: string;
  is_active: boolean;
} {
  if (!isRecord(value)) {
    return false;
  }

  return (
    typeof value.id === "string" &&
    UUID_PATTERN.test(value.id) &&
    typeof value.email === "string" &&
    value.email.length >= 3 &&
    value.email.length <= 320 &&
    value.email.includes("@") &&
    typeof value.is_active === "boolean"
  );
}

export async function GET(request: NextRequest) {
  const token = request.cookies.get(COOKIE_NAME)?.value;

  if (!token) {
    return notAuthenticated();
  }

  if (
    token.length < 16 ||
    token.length > 8192 ||
    /\s/.test(token)
  ) {
    return notAuthenticated(true);
  }

  const url = getBackendUrl();

  if (!url) {
    return jsonResponse(
      {
        authenticated: false,
        message: "Session service is not configured.",
      },
      503,
    );
  }

  let upstream: Response;

  try {
    upstream = await fetch(url, {
      method: "GET",
      headers: {
        Accept: "application/json",
        Authorization: `Bearer ${token}`,
      },
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch {
    return jsonResponse(
      {
        authenticated: false,
        message: "Session service is temporarily unavailable.",
      },
      503,
    );
  }

  if (upstream.status === 401 || upstream.status === 403) {
    return notAuthenticated(true);
  }

  if (!upstream.ok) {
    return jsonResponse(
      {
        authenticated: false,
        message: "Could not verify the session.",
      },
      upstream.status === 429 ? 429 : 503,
    );
  }

  let profile: unknown;

  try {
    profile = await readBoundedJson(upstream);
  } catch {
    return jsonResponse(
      {
        authenticated: false,
        message: "Invalid session service response.",
      },
      502,
    );
  }

  if (!validUser(profile)) {
    return jsonResponse(
      {
        authenticated: false,
        message: "Invalid session service response.",
      },
      502,
    );
  }

  if (!profile.is_active) {
    return notAuthenticated(true);
  }

  return jsonResponse(
    {
      authenticated: true,
      user: {
        id: profile.id,
        email: profile.email,
        is_active: profile.is_active,
      },
    },
    200,
  );
}
