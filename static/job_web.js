// Keep the applied list view in this tab, including after intermediate pages.
// Explicit context in a detail link always takes precedence over this fallback.
function restoreJobListNavigation() {
  try {
    const storageKey = "job-miner:list-url";
    const list = document.querySelector("[data-job-list-url]");
    if (list) {
      sessionStorage.setItem(storageKey, list.dataset.jobListUrl);
      return;
    }
    const back = document.querySelector("[data-back-to-jobs]");
    const params = new URLSearchParams(window.location.search);
    if (!back || ["employment", "archive", "q", "source", "remote", "page", "sort", "order", "availability", "application", "favorite"].some((key) => params.has(key))) return;
    const saved = sessionStorage.getItem(storageKey);
    if (!saved) return;
    const target = new URL(saved, window.location.origin);
    const fallback = new URL(back.href);
    if (target.origin === fallback.origin && target.pathname === fallback.pathname) {
      back.href = target.href;
    }
  } catch {
    // Navigation still works when browser storage is unavailable.
  }
}
restoreJobListNavigation();
window.addEventListener("pageshow", restoreJobListNavigation);

document.querySelectorAll("form[data-resume-download-return]").forEach((form) => {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = "Generating resume…";
    form.querySelector('[role="alert"]')?.remove();
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
      });
      if (!response.ok) throw new Error("Resume generation failed");
      const disposition = response.headers.get("Content-Disposition") || "";
      const filename = disposition.match(/filename="?([^";]+)"?/);
      if (!disposition.includes("attachment") || !filename) {
        throw new Error("No resume download returned");
      }
      const downloadUrl = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = downloadUrl;
      link.download = filename[1];
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(downloadUrl), 60000);
      window.location.assign(form.dataset.resumeDownloadReturn);
    } catch {
      const error = document.createElement("p");
      error.className = "alert alert-danger mt-3";
      error.setAttribute("role", "alert");
      error.textContent = "The resume could not be downloaded. Please try again.";
      form.appendChild(error);
      button.disabled = false;
      button.textContent = label;
    }
  });
});

document.querySelectorAll("form[data-hide-job]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (!window.confirm("Remove this job from the list? It will remain saved and won’t be collected again.")) {
      event.preventDefault();
    }
  });
});

document.querySelectorAll("tr[data-href]").forEach((row) => {
  row.addEventListener("click", (event) => {
    if (event.target.closest("a, button, input, select")) return;
    window.location.href = row.dataset.href;
  });
});

document.querySelectorAll("form[data-start-search]").forEach((form) => {
  form.addEventListener("submit", () => {
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    button.textContent = "Starting search…";
  });
});
const addJobDialog = document.querySelector("#add-job-dialog");
if (addJobDialog) {
  const withoutUrl = addJobDialog.querySelector("#add-job-without-url");
  const url = addJobDialog.querySelector("#add-job-url");
  function updateUrlRequirement() {
    url.required = !withoutUrl.checked;
    url.disabled = withoutUrl.checked;
  }
  withoutUrl.addEventListener("change", updateUrlRequirement);
  updateUrlRequirement();
  document.querySelector("[data-open-add-job]").addEventListener("click", () => addJobDialog.showModal());
  addJobDialog.querySelectorAll("[data-close-add-job]").forEach((button) => {
    button.addEventListener("click", () => addJobDialog.close());
  });
  if (addJobDialog.hasAttribute("data-open-on-load")) addJobDialog.showModal();
}

const resumeBriefDialog = document.querySelector("#resume-brief-dialog");
if (resumeBriefDialog) {
  document.querySelector("[data-open-resume-brief]").addEventListener("click", () => resumeBriefDialog.showModal());
  resumeBriefDialog.querySelectorAll("[data-close-resume-brief]").forEach((button) => {
    button.addEventListener("click", () => resumeBriefDialog.close());
  });
  if (resumeBriefDialog.hasAttribute("data-open-on-load")) resumeBriefDialog.showModal();
}

// Confirm before queuing GPU work; cancellation never submits the form.
document.querySelectorAll("form[data-run-fit-grade]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    const model = form.querySelector('[name="model"]').value;
    if (model === "__openrouter__") {
      event.preventDefault();
      return;
    }
    const remoteNotice = model.startsWith("openrouter/")
      ? " The job posting and candidate evidence will be sent to OpenRouter; API charges may apply." : "";
    if (!window.confirm(`Run a new fit grade using ${model}? ${form.dataset.confirmMessage}${remoteNotice}`)) {
      event.preventDefault();
      return;
    }
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    button.textContent = "Queuing fit grade…";
  });
});

const openrouterDialog = document.querySelector("#openrouter-dialog");
if (openrouterDialog) {
  const selects = document.querySelectorAll("[data-model-picker]");
  const previousValues = new Map(Array.from(selects, (picker) => [picker, picker.value]));
  let select = selects[0];
  const search = document.querySelector("#openrouter-search");
  const list = document.querySelector("#openrouter-models");
  const message = document.querySelector("#openrouter-message");
  const retry = document.querySelector("#openrouter-retry");
  let previous = "";
  let models = null;
  function price(value) {
    const number = Number(value);
    return value == null || !Number.isFinite(number) || number < 0
      ? "unavailable" : `$${(number * 1000000).toLocaleString(undefined, {maximumFractionDigits: 4})}/M tokens`;
  }
  function renderModels() {
    list.replaceChildren();
    const query = search.value.toLowerCase();
    const matches = models.filter((model) => `${model.name} ${model.id}`.toLowerCase().includes(query));
    message.textContent = `${matches.length} models. Published token prices; actual charges may vary.`;
    matches.forEach((model) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "list-group-item list-group-item-action";
      const title = document.createElement("strong");
      title.textContent = model.name;
      const details = document.createElement("div");
      details.className = "small text-secondary";
      details.textContent = `${model.id.replace(/^openrouter\//, "")} · Context: ${model.context_length ?? "unavailable"} · Input: ${price(model.prompt_price)} · Output: ${price(model.completion_price)}`;
      button.append(title, details);
      button.addEventListener("click", () => {
        let option = Array.from(select.options).find((item) => item.value === model.id);
        if (!option) {
          option = new Option(`OpenRouter: ${model.name}`, model.id);
          select.add(option, select.querySelector('[value="__openrouter__"]'));
        }
        select.value = model.id;
        previous = model.id;
        openrouterDialog.close();
      });
      list.append(button);
    });
  }
  async function loadModels() {
    message.textContent = "Loading OpenRouter models…";
    retry.hidden = true;
    list.replaceChildren();
    try {
      const response = await fetch(openrouterDialog.dataset.modelsUrl);
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not load OpenRouter models.");
      models = data.models;
      renderModels();
    } catch (error) {
      message.textContent = error.message;
      retry.hidden = false;
    }
  }
  selects.forEach((picker) => {
    picker.addEventListener("change", () => {
      if (picker.value !== "__openrouter__") {
        previousValues.set(picker, picker.value);
        return;
      }
      select = picker;
      previous = previousValues.get(picker);
      openrouterDialog.showModal();
      search.focus();
      if (models) renderModels();
      else loadModels();
    });
    picker.form.addEventListener("submit", (event) => {
      if (picker.value === "__openrouter__") event.preventDefault();
    });
  });
  openrouterDialog.addEventListener("close", () => {
    select.value = previous;
    previousValues.set(select, previous);
  });
  openrouterDialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      openrouterDialog.close();
    }
  });
  document.querySelector("#openrouter-cancel").addEventListener("click", () => openrouterDialog.close());
  retry.addEventListener("click", loadModels);
  search.addEventListener("input", () => { if (models) renderModels(); });
}
