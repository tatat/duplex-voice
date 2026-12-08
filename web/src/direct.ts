// Straight to the AgentCore Runtime, with no server of our own in between (docs/cognito.md): the page signs in to a
// Cognito user pool, and brings the token to the Runtime. Only where runtime.json lies beside the page, as it does
// when the page is put out on its own (scripts/build_page.sh); served by this app's own server, it is not.
//
// runtime.json: {"region": "...", "runtime": "<the Runtime's ARN>", "client": "<the user pool's app client>"}

import type { Speakers } from "./protocol";

export interface Runtime {
  region: string;
  runtime: string;
  client: string;
}

// Not there (this app's own server has none): null. There and not readable is a failure, told as one: taken for
// "not there", a page put out on its own would go on to ask a server it does not have.
export const directReady: Promise<Runtime | null> = fetch("runtime.json", { cache: "no-store" }).then(async (response) => {
  if (response.status === 404) return null;
  try {
    if (!response.ok) throw new Error(String(response.status));
    const config: Runtime = await response.json();
    if (!config.region || !config.runtime || !config.client) throw new Error("region, runtime, client");
    return config;
  } catch (error) {
    throw new Error(`runtime.json を読めません（${error instanceof Error ? error.message : error}）`);
  }
});
directReady.catch(() => {}); // whoever awaits it is told; it is not also an unhandled rejection

/** Asks the person to sign in: `submit` resolves once they have, and throws what Cognito said when they could not. */
export type SignIn = (submit: (user: string, password: string) => Promise<void>) => void;

let signIn: SignIn = () => {};

/** Who shows the form when a token is needed and there is none (the app, as it starts). */
export function onSignIn(ask: SignIn): void {
  signIn = ask;
}

// The room's Runtime session: the same for everyone in it, and 33 characters at least (as remote.py makes it).
// The name's length goes before it, so that the filling at the end is not taken for part of a name.
function session(room: string): string {
  return `duplex-voice-room-${room.length}-${room}`.padEnd(33, "-");
}

interface Authentication {
  AccessToken: string;
  RefreshToken?: string;
  ExpiresIn: number;
}

interface Kept {
  access?: string;
  refresh?: string;
  expires?: number;
}

async function cognito(config: Runtime, target: string, body: object): Promise<Authentication> {
  const response = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
    method: "POST",
    headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": `AWSCognitoIdentityProviderService.${target}` },
    body: JSON.stringify(body),
  });
  const answer = await response.json();
  if (!response.ok) throw new Refused(answer.message || answer.__type || String(response.status));
  return answer.AuthenticationResult;
}

/** Cognito answered, and said no (as against not being reached at all). */
export class Refused extends Error {}

const kept = (): Kept => JSON.parse(sessionStorage.cognito || "{}");

// Kept for the tab only: a new tab signs in again.
function keep(result: Authentication): string {
  sessionStorage.cognito = JSON.stringify({
    access: result.AccessToken,
    refresh: result.RefreshToken || kept().refresh,
    expires: Date.now() + (result.ExpiresIn - 60) * 1000,
  } satisfies Kept);
  return result.AccessToken;
}

// Who signed in, as the token says: the room calls this page by it (the container reads it from the token too).
function nameIn(token: string): string {
  try {
    return JSON.parse(atob(token.split(".")[1]!.replace(/-/g, "+").replace(/_/g, "/"))).username || "";
  } catch {
    return "";
  }
}

let getting: Promise<string> | null = null;

/** A token still good for a minute: the one kept, a new one from the refresh token, or one the person signs in for.
 *  Asked for by several at once (the lobby looking at the room, a conversation beginning), it is got once, for all
 *  of them: two forms, of which only the later could be answered, left the first asker waiting for good. */
export function token(config: Runtime): Promise<string> {
  const had = kept();
  if (had.access && Date.now() < (had.expires ?? 0)) return Promise.resolve(had.access);
  getting ??= get(config, had).finally(() => (getting = null));
  return getting;
}

async function get(config: Runtime, had: Kept): Promise<string> {
  if (had.refresh) {
    try {
      return keep(await cognito(config, "InitiateAuth", {
        AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: config.client, AuthParameters: { REFRESH_TOKEN: had.refresh },
      }));
    } catch (error) {
      // Not reached (offline, a moment's failure): what is kept is still good, and the asker is told to try again.
      if (!(error instanceof Refused)) throw new Error("サインインを更新できません（ネットワークを確かめてください）。");
      delete sessionStorage.cognito; // run out or taken back: sign in again
    }
  }
  return new Promise((resolve) => {
    signIn(async (user, password) => {
      resolve(keep(await cognito(config, "InitiateAuth", {
        AuthFlow: "USER_PASSWORD_AUTH", ClientId: config.client, AuthParameters: { USERNAME: user.trim(), PASSWORD: password },
      })));
    });
  });
}

function address(config: Runtime, path: string): string {
  return `bedrock-agentcore.${config.region}.amazonaws.com/runtimes/${encodeURIComponent(config.runtime)}/${path}`;
}

/** What api/speakers answers, asked of the room's own session: its container wakes while the page is looked at. */
export async function directSpeakers(config: Runtime, room: string): Promise<Speakers> {
  const bearer = await token(config);
  const response = await fetch(`https://${address(config, "invocations")}?qualifier=DEFAULT`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${bearer}`,
      "Content-Type": "application/json",
      "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": session(room),
    },
    body: JSON.stringify({ op: "speakers", room }),
  });
  if (!response.ok) throw new Error(`Runtime ${response.status}`);
  return { ...(await response.json()), signed: nameIn(bearer) };
}

/** Out: the refresh token is taken back at Cognito (as far as it can be), and the tab forgets what it kept. */
export async function directLogout(config: Runtime | null): Promise<void> {
  const had = kept();
  delete sessionStorage.cognito;
  if (config && had.refresh) {
    await cognito(config, "RevokeToken", { ClientId: config.client, Token: had.refresh }).catch(() => {});
  }
  location.reload();
}

/** The conversation's socket. A browser cannot set headers on one, so the token goes as a subprotocol. */
export async function directSocket(config: Runtime, room: string): Promise<WebSocket> {
  const bearer = await token(config);
  const encoded = btoa(bearer).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return new WebSocket(
    `wss://${address(config, "ws")}?X-Amzn-Bedrock-AgentCore-Runtime-Session-Id=${encodeURIComponent(session(room))}`,
    [`base64UrlBearerAuthorization.${encoded}`, "base64UrlBearerAuthorization"],
  );
}
