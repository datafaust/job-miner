const labelForm = document.querySelector("form[data-experiment-label]");
if (labelForm) {
  let saving = false;
  labelForm.addEventListener("submit", (event) => {
    if (saving) {
      event.preventDefault();
      return;
    }
    saving = true;
    labelForm.setAttribute("aria-busy", "true");
  });
  window.addEventListener("pageshow", () => {
    saving = false;
    labelForm.removeAttribute("aria-busy");
  });
  document.addEventListener("keydown", (event) => {
    if (saving || event.repeat || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target.closest("input, textarea, select, [contenteditable]")) return;
    const button = ["1", "2", "3"].includes(event.key)
      ? labelForm.querySelector(`[data-label-key="${event.key}"]`) : null;
    const link = event.key === "ArrowLeft" ? document.querySelector("[data-experiment-previous]")
      : event.key === "ArrowRight" ? document.querySelector("[data-experiment-next]") : null;
    if (button || link) {
      event.preventDefault();
      if (button) labelForm.requestSubmit(button);
      else link.click();
    }
  });
}
