// Talking to the server. Every failure becomes a ServerError with a message fit to show.

class ServerError extends Error {
  constructor(message, code, status) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function request(method, path, body) {
  const options = { method, headers: { Accept: "application/json" } };
  if (body instanceof FormData) {
    options.body = body; // the browser adds the content type itself
  } else if (method !== "GET") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body || {});
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ServerError(
      "Blunder Lab is not answering. Check that the window you started it from is still open.",
      "offline",
      0,
    );
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const message = data && data.error ? data.error : "Something went wrong. Try again.";
    throw new ServerError(message, data ? data.code : "bug", response.status);
  }
  return data;
}

export const get = (path) => request("GET", path);
export const post = (path, body) => request("POST", path, body);
export const remove = (path) => request("DELETE", path);

export const playerId = Number(document.body.dataset.playerId || 0);
export const ofPlayer = (path) => `/api/players/${playerId}/${path}`;
export const page = (path) => `/p/${playerId}/${path}`;
