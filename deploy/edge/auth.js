// At CloudFront's edge, before a request is looked up (viewer request): whoever has signed in at Cognito is let
// through, and anyone else is sent there and comes back with tokens, which are kept in cookies a page's scripts
// cannot read. One function for each distribution (site.tf), each with a client of its own at the user pool, so
// that what one site holds is of no use at the other.
//
// A function at the edge is given no environment: what it needs is written beside it when it is packed
// (config.json: site.tf).
const { Authenticator } = require("cognito-at-edge");
const config = require("./config.json");

const CALLBACK = "/oauth2/idpresponse";
const SIGN_OUT = "/signout";
// Where whoever is sent to sign in was going: the library, with its forgery check on, comes back with the address
// of the callback itself in that place.
const RETURN = "__Host-duplex.return";

const authenticator = new Authenticator({
  region: config.region,
  userPoolId: config.userPoolId,
  userPoolAppId: config.userPoolAppId,
  userPoolDomain: config.userPoolDomain,
  parseAuthPath: CALLBACK,
  cookiePath: "/",
  disableCookieDomain: true, // the cookies are this host's alone: not its parent's, which the other site shares
  httpOnly: true,
  sameSite: "Lax",
  cookieExpirationDays: 1, // as long as the client's refresh token lasts
  csrfProtection: { nonceSigningSecret: config.nonceSigningSecret },
  // Out: the cookies are taken back here, and then what the user pool's own page keeps of the browser.
  // (Only where the site is the one a person signs out of: a page of the other, which is written in a
  // conversation, is not to be the one that does it.)
  ...(config.signOut && {
    logoutConfiguration: {
      logoutUri: SIGN_OUT,
      logoutRedirectUri: `https://${config.userPoolDomain}/logout?${new URLSearchParams({ client_id: config.userPoolAppId, logout_uri: `https://${config.host}/` })}`,
    },
  }),
  logLevel: "warn",
});

const cookie = (value, age) => ({
  key: "Set-Cookie",
  value: `${RETURN}=${value}; Path=/; Max-Age=${age}; Secure; HttpOnly; SameSite=Lax`,
});

// The path kept in the cookie, where it is one of this site's: anything else is the top.
function kept(request) {
  for (const header of request.headers.cookie || []) {
    for (const pair of header.value.split(";")) {
      const at = pair.indexOf("=");
      if (at < 0 || pair.slice(0, at).trim() !== RETURN) continue;
      try {
        const path = decodeURIComponent(pair.slice(at + 1).trim());
        // eslint-disable-next-line no-control-regex
        if (/^\/(?![\/\\])/.test(path) && !/[\x00-\x1f\x7f\\]/.test(path)) return path;
      } catch {
        // not a path we wrote
      }
    }
  }
  return "/";
}

exports.handler = async (event) => {
  const { request } = event.Records[0].cf;
  // A page given out here may itself be sent back from the user pool with a code of its own (in the address it was
  // asked with): the library would take any code for one of its own, so it is shown the request without it.
  const shown = request.uri === CALLBACK ? request : { ...request, querystring: "" };
  const response = await authenticator.handle({ Records: [{ cf: { ...event.Records[0].cf, request: shown } }] });
  if (response === shown) {
    // Signed in already, and at the callback all the same (a second tab's sign-in, ended after the first's): on to
    // where it was going, and not to a file of that name.
    return request.uri === CALLBACK ? { status: "302", headers: { location: [{ key: "Location", value: kept(request) }], "set-cookie": [cookie("", 0)] } } : request;
  }
  if (response.status !== "302") return response;
  const headers = (response.headers ||= {});
  const to = headers.location?.[0]?.value || "";
  const cookies = headers["set-cookie"] || [];
  if (request.uri === CALLBACK && cookies.some((one) => /\.idToken=[^;]/.test(one.value))) {
    // Back from signing in, with the tokens set.
    headers.location = [{ key: "Location", value: kept(request) }];
    (headers["set-cookie"] ||= []).push(cookie("", 0));
  } else if (to.startsWith(`https://${config.userPoolDomain}/authorize?`)) {
    // On the way to sign in.
    const path = request.querystring ? `${request.uri}?${request.querystring}` : request.uri;
    (headers["set-cookie"] ||= []).push(cookie(encodeURIComponent(path), 600));
  } else if (request.querystring && to === `https://${request.headers.host[0].value}${request.uri}`) {
    // The tokens made new, and sent back to the same address: with what it was asked with.
    headers.location = [{ key: "Location", value: `${to}?${request.querystring}` }];
  }
  return response;
};
