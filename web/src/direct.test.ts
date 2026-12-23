// The token a page brings to the Runtime: got once for all who ask at once, and not thrown away for a moment's failure.

import { beforeEach, expect, test, vi } from "vitest";

const store: Record<string, string> = {};
vi.stubGlobal("sessionStorage", store);
// runtime.json is asked for as the module is loaded; then Cognito, as each test has it answer.
const cognito = vi.fn<(body: { AuthFlow: string }) => Promise<Response>>();
const asked: string[] = [];
let runtime: object | null = null; // what runtime.json says (null: there is none)
vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
  asked.push(url);
  if (url === "runtime.json") return runtime ? new Response(JSON.stringify(runtime)) : new Response("", { status: 404 });
  if (url.endsWith("/oauth2/token")) return new Response("{}", { status: 400 });
  return cognito(JSON.parse(String(init?.body)));
}));

// The page as it comes back from the sign-in page, with what it kept as it left: its address is put back first.
const gone: string[] = [], put: string[] = [];
store.cognitoLeaving = JSON.stringify({ state: "s1", verifier: "v1", from: "/index.html?room=r1" });
vi.stubGlobal("location", { origin: "https://app.test", pathname: "/", search: "?code=c1&state=s1", assign: (to: string) => gone.push(to) });
vi.stubGlobal("history", { replaceState: (_state: unknown, _title: string, to: string) => put.push(to) });

const { onSignIn, token } = await import("./direct");
expect(put).toEqual(["/index.html?room=r1"]);

test("a code this tab did not ask for is taken out of the address, and not traded", async () => {
  runtime = { ...CONFIG, login: "https://auth.test" };
  store.cognitoLeaving = JSON.stringify({ state: "mine", verifier: "v", from: "/" });
  for (const [search, left] of [
    ["?room=r3&code=theirs&state=theirs", "/?room=r3"],
    ["?code=theirs", "/"],
    ["?code=theirs&state=", "/"],
    ["?error=access_denied&room=r3", "/?room=r3"],
  ] as const) {
    vi.resetModules();
    put.length = asked.length = 0;
    vi.stubGlobal("location", { origin: "https://app.test", pathname: "/", search, assign: () => {} });
    await (await import("./direct")).directReady;
    expect(put).toEqual([left]);
    expect(asked).toEqual(["runtime.json"]);
  }
  expect(JSON.parse(store.cognitoLeaving!).state).toBe("mine"); // (what this tab is waiting for is still its own)
  runtime = null;
});
expect(store.cognitoLeaving).toBeUndefined();
const CONFIG = { region: "ap-northeast-1", runtime: "arn:runtime", client: "client" };
const granted = (access: string) => new Response(JSON.stringify({ AuthenticationResult: { AccessToken: access, RefreshToken: "r2", ExpiresIn: 3600 } }));

beforeEach(() => {
  for (const key of Object.keys(store)) delete store[key];
  cognito.mockReset();
});

test("two that need a token at once are answered by one sign-in", async () => {
  const forms: Array<(user: string, password: string) => Promise<void>> = [];
  onSignIn((submit) => forms.push(submit));
  cognito.mockImplementation(async () => granted("a1"));
  const lobby = token(CONFIG), conversation = token(CONFIG);
  await Promise.resolve();
  expect(forms).toHaveLength(1);
  await forms[0]!("someone", "secret");
  expect(await Promise.all([lobby, conversation])).toEqual(["a1", "a1"]);
  expect(cognito).toHaveBeenCalledTimes(1);
  expect(await token(CONFIG)).toBe("a1"); // kept: nobody is asked again
  expect(forms).toHaveLength(1);
});

test("a refresh that could not reach Cognito leaves what is kept, and says so", async () => {
  store.cognito = JSON.stringify({ access: "old", refresh: "r1", expires: 0 });
  const forms: unknown[] = [];
  onSignIn((submit) => forms.push(submit));
  cognito.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  await expect(token(CONFIG)).rejects.toThrow("サインインを更新できません");
  expect(JSON.parse(store.cognito!).refresh).toBe("r1");
  expect(forms).toHaveLength(0);
  cognito.mockImplementation(async () => granted("a2")); // and the next to ask gets one with it
  expect(await token(CONFIG)).toBe("a2");
});

test("a refresh token Cognito refuses is forgotten, and the person signs in again", async () => {
  store.cognito = JSON.stringify({ access: "old", refresh: "r1", expires: 0 });
  const forms: Array<(user: string, password: string) => Promise<void>> = [];
  onSignIn((submit) => forms.push(submit));
  cognito.mockImplementation(async (body) => body.AuthFlow === "REFRESH_TOKEN_AUTH"
    ? new Response(JSON.stringify({ __type: "NotAuthorizedException", message: "Refresh Token has been revoked" }), { status: 400 })
    : granted("a3"));
  const asked = token(CONFIG);
  await vi.waitFor(() => expect(forms).toHaveLength(1));
  expect(store.cognito).toBeUndefined();
  await forms[0]!("someone", "secret");
  expect(await asked).toBe("a3");
});

test("with the user pool's own sign-in page, whoever has no token is sent there with a challenge, and no form is shown", async () => {
  vi.stubGlobal("location", { origin: "https://app.test", pathname: "/index.html", search: "?room=r2", assign: (to: string) => gone.push(to) });
  const forms: unknown[] = [];
  onSignIn((submit) => forms.push(submit));
  // A code that was not taken is not asked for again at once: the asker is told, and the next to ask goes.
  store.cognitoFailed = "1";
  await expect(token({ ...CONFIG, login: "https://auth.test" })).rejects.toThrow("サインインできません");
  expect(store.cognitoFailed).toBeUndefined();
  expect(gone).toHaveLength(0);
  void token({ ...CONFIG, login: "https://auth.test" });
  await vi.waitFor(() => expect(gone).toHaveLength(1));
  const to = new URL(gone[0]!);
  expect(to.origin + to.pathname).toBe("https://auth.test/oauth2/authorize");
  expect(Object.fromEntries(to.searchParams)).toMatchObject({
    response_type: "code", client_id: "client", redirect_uri: "https://app.test/", scope: "openid", code_challenge_method: "S256",
  });
  const leaving = JSON.parse(store.cognitoLeaving!);
  expect(to.searchParams.get("state")).toBe(leaving.state);
  expect(leaving.from).toBe("/index.html?room=r2");
  expect(to.searchParams.get("code_challenge")).toMatch(/^[A-Za-z0-9_-]{43}$/);
  expect(leaving.verifier).not.toBe(to.searchParams.get("code_challenge"));
  expect(forms).toHaveLength(0);
  expect(cognito).not.toHaveBeenCalled();
});
