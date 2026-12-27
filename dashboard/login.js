"use strict";
// 로그인 뒤에는 보던 화면의 해시만 되살린다. 다른 주소로는 보내지 않는다.
const form = document.getElementById("login"), field = document.getElementById("token");
const error = document.getElementById("login-error"), button = form.querySelector("button");

// 로그인한 화면에서 401을 받고 온 경우만. 처음 여는 사람에게는 보이지 않는다
document.getElementById("login-reason").hidden = !new URLSearchParams(location.search).has("expired");

form.addEventListener("submit", async event => {
  event.preventDefault();
  button.disabled = true;
  error.textContent = "";
  try {
    const response = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: field.value.trim() }) });
    if (response.ok) return location.replace("/" + (location.hash.startsWith("#") ? location.hash : ""));
    const said = (await response.json().catch(() => ({}))).error;
    error.textContent = response.status === 401 ? `${said || "토큰이 맞지 않습니다."} PC의 토큰 파일을 다시 확인해 전체를 붙여 넣으세요.`
      : said || `서버가 응답하지 않습니다(HTTP ${response.status}). 재시작 중일 수 있으니 잠시 뒤 다시 누르고, 계속되면 SSH에서 bash dashboard/boot.sh를 실행하세요.`;
  } catch { error.textContent = "서버에 연결하지 못했습니다. Tailscale이 켜져 있는지 확인하고 잠시 뒤 다시 누르세요."; }
  button.disabled = false;
  field.focus();
});
field.focus();
