
import { NextRequest, NextResponse } from "next/server";

const COOKIE_NAME = "caas_access_token";
const DEV_API_URL = "http://127.0.0.1:8000";
const MAX_BODY_LENGTH = 8_192;
const MAX_RESPONSE_LENGTH = 16_384;
const REQUEST_TIMEOUT_MS = 10_000;

type LoginReply = {
  access_token?: unknown;
  token_type?: unknown;
  expires_in?: unknown;
};

function reply(message: string, status: number) {
  return NextResponse.json(
    { success: false, message },
    {
      status,
      headers: { "Cache-Control": "no-store" },
    },
  );
}

async function readBoundedBody(
  request: NextRequest,
  maxLength: number,
): Promise<string | null> {
  if (!request.body) {
    return null;
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalLength = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();

      if (done) {
        break;
      }

      totalLength += value.byteLength;

      if (totalLength > maxLength) {
        await reader.cancel();
        return null;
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

  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(combined);
  } catch {
    return null;
  }
}

async function readBoundedResponse(
  response: Response,
  maxLength: number,
): Promise<string | null> {
  const contentLength = response.headers.get("content-length");

  if (contentLength && Number(contentLength) > maxLength) {
    return null;
  }

  if (!response.body) {
    return null;
  }

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalLength = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();

      if (done) {
        break;
      }

      totalLength += value.byteLength;

      if (totalLength > maxLength) {
        await reader.cancel();
        return null;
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

  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(combined);
  } catch {
    return null;
  }
}

function getLoginUrl(): string | null {
  const apiBase =
    process.env.CAAS_API_BASE_URL ||
    (process.env.NODE_ENV === "development" ? DEV_API_URL : "");

  if (!apiBase) {
    return null;
  }

  try {
    const base = new URL(apiBase);

    if (
      !["http:", "https:"].includes(base.protocol) ||
      base.username ||
      base.password ||
      base.search ||
      base.hash
    ) {
      return null;
    }

    return new URL("/api/v1/auth/login", base).toString();
  } catch {
    return null;
  }
}

export async function POST(request: NextRequest) {
  // Reject cross-origin browser requests before processing credentials.
  const origin = request.headers.get("origin");

  if (origin && origin !== request.nextUrl.origin) {
    return reply("Request origin is not allowed.", 403);
  }

  const fetchSite = request.headers.get("sec-fetch-site");

  if (fetchSite === "cross-site") {
    return reply("Request origin is not allowed.", 403);
  }

  const contentType = request.headers
    .get("content-type")
    ?.split(";")[0]
    .trim()
    .toLowerCase();

  if (contentType !== "application/json") {
    return reply("Send credentials as JSON.", 415);
  }

  const contentLength = request.headers.get("content-length");

  if (
    contentLength &&
    (!/^\d+$/.test(contentLength) ||
      Number(contentLength) > MAX_BODY_LENGTH)
  ) {
    return reply("Request is too large.", 413);
  }

  const body = await readBoundedBody(request, MAX_BODY_LENGTH);

  if (body === null) {
    return reply("Request is too large or contains invalid text.", 413);
  }

  let credentials: unknown;

  try {
    credentials = JSON.parse(body);
  } catch {
    return reply("Invalid JSON request.", 400);
  }

  if (
    typeof credentials !== "object" ||
    credentials === null ||
    Array.isArray(credentials)
  ) {
    return reply("Email and password are required.", 400);
  }

  const fields = credentials as Record<string, unknown>;
  const allowedKeys = new Set(["email", "password"]);

  if (Object.keys(fields).some((key) => !allowedKeys.has(key))) {
    return reply("Invalid login request.", 400);
  }

  const email =
    typeof fields.email === "string" ? fields.email.trim().toLowerCase() : "";
  const password = fields.password;

  if (
    email.length < 3 ||
    email.length > 320 ||
    !email.includes("@") ||
    typeof password !== "string" ||
    password.length < 1 ||
    password.length > 128
  ) {
    return reply("Enter a valid email and password.", 400);
  }

  const loginUrl = getLoginUrl();

  if (!loginUrl) {
    return reply("Authentication service is not configured correctly.", 503);
  }

  let upstream: Response;

  try {
    upstream = await fetch(loginUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({ email, password }),
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch {
    return reply("Authentication service is unreachable. Try again.", 503);
  }

  if (upstream.status === 400 || upstream.status === 401) {
    return reply("Incorrect email or password.", 401);
  }

  if (upstream.status === 429) {
    return reply("Too many attempts. Please try again later.", 429);
  }

  if (!upstream.ok) {
    return reply("Unable to sign in right now. Please try again.", 503);
  }

  const responseBody = await readBoundedResponse(
    upstream,
    MAX_RESPONSE_LENGTH,
  );

  if (responseBody === null) {
    return reply("Authentication service returned an invalid response.", 502);
  }

  let data: LoginReply;

  try {
    data = JSON.parse(responseBody) as LoginReply;
  } catch {
    return reply("Authentication service returned an invalid response.", 502);
  }

  const token = data.access_token;
  const duration = data.expires_in;

  if (
    typeof token !== "string" ||
    token.length < 16 ||
    token.length > 8_192 ||
    data.token_type !== "bearer" ||
    typeof duration !== "number" ||
    !Number.isSafeInteger(duration) ||
    duration <= 0
  ) {
    return reply("Authentication service returned an invalid response.", 502);
  }

  const response = NextResponse.json(
    { success: true },
    {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    },
  );

  response.cookies.set({
    name: COOKIE_NAME,
    value: token,
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: duration,
  });

  return response;
}
