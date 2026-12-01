// Talks to the Flask backend. Each function matches a route in backend/app.py.
//
// Security: the login lives in an httpOnly cookie that Flask sets. JavaScript
// (including any malicious script) can't read it, so there's no token here at all.
// The browser sends the cookie by itself. For anything that changes data, we also
// send the CSRF token, which proves the request came from our own page.

// Flask puts this one in a readable cookie on purpose: other sites can't read
// our cookies, so only our page can copy it into the X-CSRF-TOKEN header
function getCsrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)csrf_access_token=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

async function request(path, { method = "GET", body } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (method !== "GET") {
    headers["X-CSRF-TOKEN"] = getCsrfToken();
  }

  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin", // send the login cookie, but only to our own server
    });
  } catch {
    throw new Error("Can't reach the server. Is `npm run dev` still running?");
  }

  // Flask always answers with JSON. If we can't read it, Flask is off or it crashed.
  const data = await response.json().catch(() => null);
  if (data === null) {
    throw new Error("Flask isn't answering. Check the Flask window for an error.");
  }

  if (!response.ok) {
    const error = new Error(data.error || "Something went wrong.");
    error.status = response.status; // 401 means not logged in (or the login expired)
    throw error;
  }
  return data;
}

// use_cookie tells Flask to log us in with a cookie instead of sending a token back
export const register = (email, password) =>
  request("/api/register", { method: "POST", body: { email, password, use_cookie: true } });

export const login = (email, password) =>
  request("/api/login", { method: "POST", body: { email, password, use_cookie: true } });

export const logout = () => request("/api/logout", { method: "POST" });

export const getMe = () => request("/api/me");

export const checkBarcode = (barcode, type) =>
  request("/api/scans", { method: "POST", body: { barcode, barcode_type: type } });

export const getScans = () => request("/api/scans");

export const getProfile = () => request("/api/profile");

export const saveProfile = (triggers) => request("/api/profile", { method: "PUT", body: { triggers } });

//deletes your account and everything in it. Flask checks the password first. 
export const deleteAccount = (password) => request("/api/account")
// encodeURIComponent so nothing weird can sneak into the URL (Flask checks it too)
export const getSwaps = (barcode) => request(`/api/products/${encodeURIComponent(barcode)}/swaps`);
