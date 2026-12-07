// Straight to the AgentCore Runtime, with no server of our own in between (docs/cognito.md): the page signs in to a
// Cognito user pool, and brings the token to the Runtime. Only where runtime.json lies beside the page, as it does
// when the page is put out on its own (scripts/build_page.sh); served by this app's own server, it is not.
//
// runtime.json: {"region": "...", "runtime": "<the Runtime's ARN>", "client": "<the user pool's app client>"}

const directReady = fetch("runtime.json", { cache: "no-store" })
  .then((response) => (response.ok ? response.json() : null))
  .catch(() => null);

// The room's Runtime session: the same for everyone in it, and 33 characters at least (as remote.py makes it).
function directSession(room) {
  return `duplex-voice-room-${room}`.padEnd(33, "-");
}

async function directCognito(config, target, body) {
  const response = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
    method: "POST",
    headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": `AWSCognitoIdentityProviderService.${target}` },
    body: JSON.stringify(body),
  });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.message || answer.__type || response.status);
  return answer.AuthenticationResult;
}

// Kept for the tab only: a new tab signs in again.
function directKeep(result) {
  const kept = JSON.parse(sessionStorage.cognito || "{}");
  sessionStorage.cognito = JSON.stringify({
    access: result.AccessToken,
    refresh: result.RefreshToken || kept.refresh,
    expires: Date.now() + (result.ExpiresIn - 60) * 1000,
  });
  return result.AccessToken;
}

// Who signed in, as the token says: the room calls this page by it (the container reads it from the token too).
function directName(token) {
  try {
    return JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).username || "";
  } catch {
    return "";
  }
}

// A token still good for a minute: the one kept, a new one from the refresh token, or one the person signs in for.
async function directToken(config) {
  const kept = JSON.parse(sessionStorage.cognito || "{}");
  if (kept.access && Date.now() < kept.expires) return kept.access;
  if (kept.refresh) {
    try {
      return directKeep(await directCognito(config, "InitiateAuth", {
        AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: config.client, AuthParameters: { REFRESH_TOKEN: kept.refresh },
      }));
    } catch {
      delete sessionStorage.cognito; // run out or taken back: sign in again
    }
  }
  const form = $("login");
  const was = document.body.dataset.screen; // where the page goes back to once signed in
  showScreen("login");
  $("login-user").focus();
  return new Promise((resolve) => {
    form.onsubmit = async (event) => {
      event.preventDefault();
      $("login-error").textContent = "";
      try {
        const token = directKeep(await directCognito(config, "InitiateAuth", {
          AuthFlow: "USER_PASSWORD_AUTH", ClientId: config.client,
          AuthParameters: { USERNAME: $("login-user").value.trim(), PASSWORD: $("login-password").value },
        }));
        $("login-password").value = "";
        showScreen(was);
        resolve(token);
      } catch (error) {
        $("login-error").textContent = `ログインできません: ${error.message}`;
      }
    };
  });
}

function directAddress(config, path) {
  return `bedrock-agentcore.${config.region}.amazonaws.com/runtimes/${encodeURIComponent(config.runtime)}/${path}`;
}

// What api/speakers answers, asked of the room's own session: its container wakes while the page is looked at.
async function directSpeakers(config, room) {
  const token = await directToken(config);
  const response = await fetch(`https://${directAddress(config, "invocations")}?qualifier=DEFAULT`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": directSession(room),
    },
    body: JSON.stringify({ op: "speakers", room }),
  });
  if (!response.ok) throw new Error(`Runtime ${response.status}`);
  return { ...(await response.json()), signed: directName(token) };
}

// Out: the refresh token is taken back at Cognito (as far as it can be), and the tab forgets what it kept.
async function directLogout(config) {
  const kept = JSON.parse(sessionStorage.cognito || "{}");
  delete sessionStorage.cognito;
  if (kept.refresh) {
    await directCognito(config, "RevokeToken", { ClientId: config.client, Token: kept.refresh }).catch(() => {});
  }
  location.reload();
}

// The conversation's socket. A browser cannot set headers on one, so the token goes as a subprotocol.
async function directSocket(config, room) {
  const token = await directToken(config);
  const encoded = btoa(token).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const session = encodeURIComponent(directSession(room));
  return new WebSocket(
    `wss://${directAddress(config, "ws")}?X-Amzn-Bedrock-AgentCore-Runtime-Session-Id=${session}`,
    [`base64UrlBearerAuthorization.${encoded}`, "base64UrlBearerAuthorization"],
  );
}
