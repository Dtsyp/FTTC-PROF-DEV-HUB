const password = document.getElementById("password");
const toggle = document.querySelector(".toggle");
toggle.hidden = false;
toggle.addEventListener("click", () => {
  const show = password.type === "password";
  password.type = show ? "text" : "password";
  toggle.textContent = show ? "Скрыть" : "Показать";
  toggle.setAttribute("aria-pressed", String(show));
});
