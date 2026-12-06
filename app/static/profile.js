const accountPanel = document.querySelector("#account");
const profilePanel = document.querySelector("#profile");
const loginPanel = document.querySelector("#local-login");
const profileMessage = document.querySelector("#profile-message");
const nameField = document.querySelector("#profile-name");
const rolesField = document.querySelector("#profile-roles");
const retryProfile = document.querySelector("#profile-retry");
const profileTimeoutMs = 5000;
const roleNames = { teacher: "Преподаватель", supervisor: "Руководитель" };

function clearProfile() {
  document.dispatchEvent(new CustomEvent("profilechange", {detail: null}));
  profilePanel.hidden = true;
  loginPanel.hidden = true;
  retryProfile.hidden = true;
  nameField.textContent = "";
  rolesField.textContent = "";
}

let profileVersion = 0;

async function loadProfile() {
  const version = ++profileVersion;
  clearProfile();
  profileMessage.textContent = "Загружаем профиль…";
  try {
    const response = await fetch("/api/me", { cache: "no-store", signal: AbortSignal.timeout(profileTimeoutMs) });
    if (response.ok) {
      const profile = await response.json();
      if (version !== profileVersion) return;
      nameField.textContent = profile.display_name;
      rolesField.textContent = profile.roles.map(role => roleNames[role] ?? role).join(" · ");
      profileMessage.textContent = "";
      document.querySelector("#meeting-nav").hidden = !profile.roles.includes("supervisor");
      profilePanel.hidden = false;
      document.dispatchEvent(new CustomEvent("profilechange", {detail: profile}));
      return;
    }
    if (response.headers.get("X-FTTC-Demo-Login") === "required") {
      location.reload();
      return;
    }
    if (response.status !== 401) throw new Error();
    const options = await fetch("/api/auth/options", { cache: "no-store", signal: AbortSignal.timeout(profileTimeoutMs) });
    if (!options.ok) throw new Error();
    const local = (await options.json()).local_login === true;
    if (version !== profileVersion) return;
    loginPanel.hidden = !local;
    profileMessage.textContent = local ? "Выберите тестовый профиль для входа."
      : "Вход в пилот пока не подключён.";
  } catch {
    if (version !== profileVersion) return;
    profileMessage.textContent = "Не удалось загрузить профиль.";
    retryProfile.hidden = false;
  }
}

const sessionChangeKey = "fttc-session-change";
const sessionChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel(sessionChangeKey) : null;
sessionChannel?.addEventListener("message", loadProfile);

function notifySessionChange() {
  try {
    localStorage.setItem(sessionChangeKey, crypto.randomUUID());
  } catch {
    sessionChannel?.postMessage("changed");
  }
}

async function changeSession(account) {
  const buttons = accountPanel.querySelectorAll("button");
  buttons.forEach(button => { button.disabled = true; });
  try {
    const response = await fetch(account ? "/api/auth/local-login" : "/api/auth/logout", {
      method: "POST",
      signal: AbortSignal.timeout(profileTimeoutMs),
      headers: { "Content-Type": "application/json", "X-FTTC-Action": "session" },
      body: account ? JSON.stringify({ account }) : undefined,
    });
    if (response.status !== 204) throw new Error();
    notifySessionChange();
    if (!account) history.replaceState(null, "", location.pathname);
    await loadProfile();
  } catch {
    profileMessage.textContent = account ? "Не удалось войти. Проверьте подготовку тестовых профилей."
      : "Сервер не подтвердил выход. Повторите попытку.";
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

loginPanel.querySelectorAll("button").forEach(button => {
  button.addEventListener("click", () => changeSession(button.dataset.account));
});
document.querySelector("#logout").addEventListener("click", () => changeSession(null));
retryProfile.addEventListener("click", loadProfile);
window.addEventListener("pageshow", loadProfile);
window.addEventListener("storage", event => {
  if (event.key === sessionChangeKey) loadProfile();
});
