// The token a page brings to the Runtime: got once for all who ask at once, and not thrown away for a moment's failure.

import { beforeEach, expect, test, vi } from "vitest";

const store: Record<string, string> = {};
vi.stubGlobal("sessionStorage", store);
// runtime.json is asked for as the module is loaded; then Cognito, as each test has it answer.
const cognito = vi.fn<(body: { AuthFlow: string }) => Promise<Response>>();
vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
  if (url === "runtime.json") return new Response("", { status: 404 });
  return cognito(JSON.parse(String(init?.body)));
}));

const { onSignIn, token } = await import("./direct");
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
