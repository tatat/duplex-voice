// Straight to the AgentCore Runtime, with no server of our own in between (docs/cognito.md): the page signs in to a
// Cognito user pool, and brings the token to the Runtime. Only where runtime.json lies beside the page, as it does
// when the page is put out on its own (scripts/build_page.sh); served by this app's own server, it is not.
//
// runtime.json: {"region": "...", "runtime": "<the Runtime's ARN>", "client": "<the user pool's app client>"}
// With "login" as well (the origin of the user pool's own sign-in page), the person signs in there and not in this
// page: where the page is given out only to whoever has signed in already (deploy/terraform/site.tf), Cognito
// knows them, and sends the browser back at once with a code, which is traded for the tokens (PKCE).

import type { Speakers } from "./protocol";

export interface Runtime {
  region: string;
  runtime: string;
  client: string;
  login?: string;
}

// Not there (this app's own server has none): null. There and not readable is a failure, told as one: taken for
// "not there", a page put out on its own would go on to ask a server it does not have.
export const directReady: Promise<Runtime | null> = fetch("runtime.json", { cache: "no-store" }).then(async (response) => {
  if (response.status === 404) return null;
  try {
    if (!response.ok) throw new Error(String(response.status));
    const config: Runtime = await response.json();
    if (!config.region || !config.runtime || !config.client) throw new Error("region, runtime, client");
    if (config.login !== undefined && !/^https:\/\/[a-z0-9.-]+$/.test(config.login)) throw new Error("login");
    await back(config).catch(() => {}); // (not traded: signed in again when a token is needed)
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
  return new Promise((resolve, reject) => {
    if (config.login) {
      if (sessionStorage.cognitoFailed) {
        delete sessionStorage.cognitoFailed; // (the next to ask tries again: opening the page again does)
        return reject(new Error("サインインできません（ページを開き直してください）。"));
      }
      return void leave(config); // (nothing more is done here: the page is left)
    }
    signIn(async (user, password) => {
      resolve(keep(await cognito(config, "InitiateAuth", {
        AuthFlow: "USER_PASSWORD_AUTH", ClientId: config.client, AuthParameters: { USERNAME: user.trim(), PASSWORD: password },
      })));
    });
  });
}

// ---- signing in at the user pool's own page

interface Leaving {
  state: string;
  verifier: string;
  from: string; // the page's own address in its site (its room is in it), which it is at again on the way back
}

const random = (bytes: number): string => url64(crypto.getRandomValues(new Uint8Array(bytes)));
const url64 = (bytes: Uint8Array): string => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
// Where Cognito sends the browser back to: this page, without what it was asked with.
const here = (): string => `${location.origin}/`;

async function leave(config: Runtime): Promise<void> {
  const leaving: Leaving = { state: random(16), verifier: random(48), from: location.pathname + location.search };
  sessionStorage.cognitoLeaving = JSON.stringify(leaving);
  const challenge = url64(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(leaving.verifier))));
  const asked = new URLSearchParams({
    response_type: "code", client_id: config.client, redirect_uri: here(), scope: "openid",
    state: leaving.state, code_challenge: challenge, code_challenge_method: "S256",
  });
  location.assign(`${config.login}/oauth2/authorize?${asked}`);
}

// Back from the sign-in page with a code: the address is put back as it was before anything else reads it (the room
// is in it), and the code kept to be traded once runtime.json says where.
const returned: { code: string; verifier: string } | null = (() => {
  const given = new URLSearchParams(location.search);
  const code = given.get("code"), state = given.get("state");
  if (!code && !given.has("error")) return null;
  let leaving: Partial<Leaving> = {};
  try {
    leaving = JSON.parse(sessionStorage.cognitoLeaving || "{}");
  } catch {
    // nothing this tab kept
  }
  if (!state || leaving.state !== state || !leaving.verifier) {
    // Not what this tab asked for: someone else sent the browser through the sign-in page and on to here (a
    // browser that is signed in is given a code without being asked). It is not traded, and not left in the
    // address either, which is passed on as the room's link.
    for (const name of ["code", "state", "error", "error_description"]) given.delete(name);
    history.replaceState(null, "", location.pathname + (given.size ? `?${given}` : ""));
    return null;
  }
  delete sessionStorage.cognitoLeaving;
  // (An address of this site's own: nothing that a browser would read as another's.)
  history.replaceState(null, "", /^\/(?![\/\\])/.test(leaving.from || "") ? leaving.from : "/");
  if (!code) sessionStorage.cognitoFailed = "1"; // refused there: told once, and not asked for over and over
  return code ? { code, verifier: leaving.verifier } : null;
})();

/** The code is traded for the tokens. One that is no longer taken is let go: whoever needs a token is told once,
 *  and goes to sign in again after. */
async function back(config: Runtime): Promise<void> {
  if (!config.login || !returned) return;
  sessionStorage.cognitoFailed = "1"; // until the tokens are here: a code that is never taken is not asked for over and over
  const response = await fetch(`${config.login}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "authorization_code", client_id: config.client, code: returned.code, redirect_uri: here(), code_verifier: returned.verifier }),
  });
  if (!response.ok) return;
  const answer = await response.json();
  keep({ AccessToken: answer.access_token, RefreshToken: answer.refresh_token, ExpiresIn: answer.expires_in });
  delete sessionStorage.cognitoFailed;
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
  // Signed in at the user pool's page, the browser is known there and to what gives this page out: both forget it.
  if (config?.login) location.assign("signout");
  else location.reload();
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

/** A connection to the room: straight to the Runtime, or through this page's own server. */
export async function roomSocket(room: string): Promise<WebSocket> {
  const direct = await directReady;
  return direct ? directSocket(direct, room) : new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?room=${room}`);
}
