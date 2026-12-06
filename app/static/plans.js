// A profile change invalidates outstanding loads, including a previous user's response.
(() => {
  const el = id => document.getElementById(id);
  const section = el("plans");
  const yearForm = el("open-year");
  const tracks = el("track-form");
  const goalForm = el("goal-form");
  const addForm = el("activity-form");
  const detail = el("plan-detail");
  const message = el("plan-message");
  let generation = 0;
  let profile = null;
  let current = null;
  const kinds = { training: "Обучение", event: "Мероприятие", project: "Работа над проектом" };
  const yearName = plan => plan.start_year ? `${plan.start_year}/${plan.start_year + 1}` : "Год не указан";

  function element(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  }

  async function api(path = "", method = "GET", body) {
    const response = await fetch("/api/plans" + path, {
      method, cache: "no-store", signal: AbortSignal.timeout(8000),
      headers: body ? { "Content-Type": "application/json", "X-FTTC-Action": "edit" } : {},
      body: body && JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json();
      const failure = new Error(typeof error.detail === "string" ? error.detail : "Проверьте поля формы.");
      failure.status = response.status;
      throw failure;
    }
    return response.status === 204 ? null : response.json();
  }

  function planLink(plan) {
    const link = element("a", plan.start_year || !plan.goal ? yearName(plan) : yearName(plan) + " · " + plan.goal);
    link.href = "?plan=" + plan.id;
    return link;
  }

  function showLibrary(items) {
    const nav = el("plan-library");
    nav.replaceChildren();
    const owners = new Map();
    for (const item of items) {
      if (!owners.has(item.owner_id)) owners.set(item.owner_id, []);
      owners.get(item.owner_id).push(item);
    }
    for (const [id, plans] of owners) {
      plans.sort((a, b) => (b.start_year || 0) - (a.start_year || 0));
      const group = element("nav", "");
      group.setAttribute("aria-label", id === profile.id ? "Мои ИПР" : plans[0].owner_name);
      group.append(element("strong", id === profile.id ? "Мои ИПР" : plans[0].owner_name));
      const latest = plans[0].start_year ? plans[0] : null;
      if (latest) group.append(planLink(latest));
      const archived = plans.filter(plan => plan !== latest);
      if (archived.length) {
        const archive = element("details", "");
        archive.append(element("summary", `Архив (${archived.length})`));
        for (const plan of archived) archive.append(planLink(plan));
        group.append(archive);
      }
      nav.append(group);
    }
  }

  function activityRow(activity, plan) {
    const row = element("div", "");
    row.className = "activity";
    row.dataset.activityId = activity.id;
    const track = plan.tracks.find(item => item.code === activity.track);
    row.append(element("small", track.name + " · " + kinds[activity.kind]),
               element("strong", activity.title), element("span", "Срок · " + activity.due_date));
    const fromCatalog = activity.source === "catalog";
    const result = fromCatalog ? "Участие отмечено · Отмечено преподавателем" : "Выполнено · " + activity.result;
    const fact = element("p", activity.result ? result : "Запланировано");
    fact.className = activity.result ? "done" : "planned";
    row.append(fact);
    if (fromCatalog && plan.editable) {
      const link = element("a", "Открыть личную запись");
      link.href = "/participations/" + activity.id;
      row.append(link);
    }
    if (!fromCatalog && plan.editable && !activity.result) {
      const form = element("form", "");
      form.className = "plan-row";
      const label = element("label", "Результат");
      const input = document.createElement("input");
      input.required = true;
      input.maxLength = 2000;
      label.append(input);
      form.append(label, element("button", "Отметить результат"));
      form.addEventListener("submit", event => {
        event.preventDefault();
        mutate(() => api(`/${plan.id}/activities/${activity.id}`, "PATCH", { result: input.value }));
      });
      row.append(form);
    }
    return row;
  }

  function draw(plan) {
    current = plan;
    detail.hidden = false;
    el("plan-heading").textContent = "ИПР · " + yearName(plan);
    el("plan-owner").textContent = plan.owner_name;
    el("plan-goal").textContent = plan.goal ? "Цель · " + plan.goal : "";
    goalForm.elements.goal.value = plan.goal;
    const selected = plan.tracks.filter(track => track.selected);
    const canFill = plan.editable && plan.start_year !== null;
    const ready = selected.length > 1;
    const options = el("track-options");
    options.replaceChildren();
    for (const track of plan.tracks) {
      const label = element("label", "");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.name = "track";
      box.value = track.code;
      box.checked = track.selected;
      box.disabled = !canFill || track.code === "learning";
      label.append(box, track.name);
      options.append(label);
    }
    tracks.querySelector("button").hidden = !canFill;
    updateTrackButton();
    el("track-hint").hidden = !canFill || ready;
    goalForm.hidden = !plan.editable || (plan.start_year !== null && !ready);
    const list = el("activity-list");
    list.replaceChildren(...plan.activities.map(activity => activityRow(activity, plan)));
    if (!plan.activities.length) list.append(element("p", "Активностей пока нет."));
    addForm.hidden = !canFill || !ready;
    addForm.reset();
    addForm.elements.track.replaceChildren(...selected.map(track => new Option(track.name, track.code)));
  }

  function updateTrackButton() {
    tracks.querySelector("button").disabled = !tracks.querySelector("input:checked:enabled");
  }

  async function load(id) {
    const version = ++generation;
    detail.hidden = true;
    current = null;
    el("plan-library").replaceChildren();
    message.textContent = "Загружаем ИПР…";
    try {
      const { items } = await api();
      if (version !== generation) return;
      showLibrary(items);
      const latest = items.filter(plan => plan.owner_id === profile.id && plan.start_year)
                          .sort((a, b) => b.start_year - a.start_year)[0];
      const selected = id || latest?.id;
      if (selected) {
        const plan = await api("/" + encodeURIComponent(selected));
        if (version !== generation) return;
        draw(plan);
      }
      message.textContent = selected ? "" : "Выберите ИПР или откройте учебный год.";
    } catch (error) {
      if (version === generation) message.textContent = error.message;
    }
  }

  async function mutate(action, {opening = false, onError} = {}) {
    const version = generation;
    const id = current?.id;
    section.inert = true;
    message.textContent = "";
    try {
      const result = await action();
      if (version !== generation) return;
      const next = opening ? result.id : id;
      history.replaceState(null, "", "?plan=" + next);
      await load(next);
    } catch (error) {
      if (version === generation) {
        onError?.();
        message.textContent = error.message;
      }
    } finally {
      section.inert = false;
    }
  }

  yearForm.addEventListener("submit", event => {
    event.preventDefault();
    mutate(() => api("", "POST", { start_year: yearForm.elements.year.valueAsNumber }), {opening: true});
  });
  tracks.addEventListener("change", updateTrackButton);
  tracks.addEventListener("submit", event => {
    event.preventDefault();
    const extra_tracks = [...tracks.querySelectorAll("input:checked:enabled")].map(box => box.value);
    if (extra_tracks.length) {
      mutate(() => api(`/${current.id}/tracks`, "PUT", { extra_tracks }), {
        onError() {
          for (const box of tracks.querySelectorAll("input")) {
            box.checked = current.tracks.some(track => track.code === box.value && track.selected);
          }
          updateTrackButton();
        },
      });
    }
  });
  goalForm.addEventListener("submit", event => {
    event.preventDefault();
    mutate(() => api("/" + current.id, "PATCH", { goal: goalForm.elements.goal.value }));
  });
  addForm.addEventListener("submit", event => {
    event.preventDefault();
    mutate(() => api(`/${current.id}/activities`, "POST", Object.fromEntries(new FormData(addForm))));
  });
  // Refresh catalog results across tabs without resetting open manual activity forms.
  let participationRefresh = 0;
  window.addEventListener("storage", async event => {
    if (event.key !== "fttc-participation-change" || !current) return;
    const displayed = current;
    const refresh = ++participationRefresh;
    try {
      const plan = await api("/" + displayed.id);
      if (current !== displayed || refresh !== participationRefresh) return;
      const list = el("activity-list");
      const existing = new Map([...list.children].map(node => [node.dataset.activityId, node]));
      list.replaceChildren(...plan.activities.map(activity =>
        activity.source === "manual" && !activity.result && plan.editable && existing.get(activity.id)?.querySelector("form")
          ? existing.get(activity.id) : activityRow(activity, plan)));
      current = plan;
    } catch (error) {
      if (current !== displayed || refresh !== participationRefresh) return;
      if ([401, 403, 404].includes(error.status)) {
        detail.hidden = true;
        current = null;
        el("activity-list").replaceChildren();
      }
      message.textContent = error.message;
    }
  });
  document.addEventListener("profilechange", event => {
    profile = event.detail;
    ++generation;
    current = null;
    section.inert = false;
    section.hidden = !profile;
    el("participation-nav").hidden = !profile?.roles.includes("teacher");
    detail.hidden = true;
    el("plan-library").replaceChildren();
    el("activity-list").replaceChildren();
    for (const id of ["plan-heading", "plan-owner", "plan-goal", "plan-message"]) el(id).textContent = "";
    goalForm.reset();
    addForm.reset();
    if (profile) {
      yearForm.hidden = !profile.roles.includes("teacher");
      yearForm.elements.year.value = new Date().getFullYear();
      load(new URLSearchParams(location.search).get("plan"));
    }
  });
})();
