"use strict";

const form = document.querySelector("#login-form");
const error = document.querySelector("#login-error");
const submit = document.querySelector("#login-submit");

function showError(text) {
  error.textContent = text;
  error.hidden = !text;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const username = form.username.value.trim();
  const password = form.password.value;
  if (!username || !password) {
    showError("Enter your username and password.");
    return;
  }
  submit.disabled = true;
  showError("");
  try {
    const res = await fetch("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
      credentials: "same-origin",
    });
    if (res.ok) {
      window.location.assign("/ui");
      return;
    }
    if (res.status === 429) {
      const wait = Math.ceil(Number(res.headers.get("Retry-After") || 900) / 60);
      showError(`Too many failed attempts. Try again in ${wait} minute(s).`);
    } else if (res.status === 401) {
      showError("Invalid username or password.");
    } else {
      showError(`Sign-in failed (HTTP ${res.status}).`);
    }
  } catch {
    showError("The server cannot be reached.");
  } finally {
    submit.disabled = false;
    form.password.value = "";
    form.password.focus();
  }
});
