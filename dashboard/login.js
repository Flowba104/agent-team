"use strict";
// 로그인 뒤에는 보던 화면의 해시만 되살린다. 다른 주소로는 보내지 않는다.
const form = document.getElementById("login"), field = document.getElementById("token");
const error = document.getElementById("login-error"), button = form.querySelector("button");

form.addEventListener("submit", async event => {
  event.preventDefault();
  button.disabled = true;
  error.textContent = "";
  try {
    const response = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: field.value.trim() }) });
    if (response.ok) return location.replace("/" + (location.hash.startsWith("#") ? location.hash : ""));
    error.textContent = (await response.json()).error || "로그인하지 못했습니다.";
  } catch { error.textContent = "서버에 연결하지 못했습니다."; }
  button.disabled = false;
  field.focus();
});
field.focus();
