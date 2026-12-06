const result = document.querySelector("#result");
const statusText = document.querySelector("#status");
const detail = document.querySelector("#detail");
const button = document.querySelector("#check");
let nextCheck;

function show(state, message, response = "") {
  result.dataset.state = state;
  statusText.textContent = message;
  detail.textContent = response;
}

async function checkConnection() {
  clearTimeout(nextCheck);
  button.disabled = true;
  show("pending", "Проверяем соединение…");
  try {
    const response = await fetch("/api/health", {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    if (response.status !== 200) {
      show("error", "Ошибка ответа API", `HTTP ${response.status}`);
      return;
    }
    const body = await response.json();
    if (body?.status !== "ok") {
      show("error", "Неожиданный ответ API");
      return;
    }
    show("ok", "FastAPI доступен", `HTTP ${response.status} · ${JSON.stringify(body)}`);
  } catch (error) {
    if (error instanceof SyntaxError) {
      show("error", "Некорректный JSON в ответе API");
    } else {
      show("error", "Нет ответа от FastAPI");
    }
  } finally {
    button.disabled = false;
    nextCheck = setTimeout(checkConnection, 10000);
  }
}

button.addEventListener("click", checkConnection);
checkConnection();
