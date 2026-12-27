// Reads a chosen PDF into the text box it belongs to. Without scripts, pasting the text still works.
for (const pick of document.querySelectorAll(".pdf")) pick.hidden = false;
document.addEventListener("change", async (event) => {
  if (!event.target.matches(".pdf input")) return;
  const file = event.target.files[0];
  const pick = event.target.closest(".pdf");
  const said = pick.querySelector("[role=status]");
  if (!file) return;
  said.textContent = "Reading…";
  try {
    if (file.size > 700000) throw new Error("That file is too large. The most is 700 KB.");
    const bytes = new Uint8Array(await file.arrayBuffer());
    let raw = "";
    for (const byte of bytes) raw += String.fromCharCode(byte);
    const pdf = btoa(raw).replaceAll("+", "-").replaceAll("/", "_");
    const answer = await fetch("/read-pdf", { method: "POST", body: new URLSearchParams({ pdf }).toString(),
      headers: { "content-type": "application/x-www-form-urlencoded" } });
    const text = await answer.text();
    if (!answer.ok || answer.redirected) throw new Error(answer.redirected ? "Sign in again first." : text);
    pick.parentElement.querySelector("textarea").value = text;
    said.textContent = "Read. The text is in the box.";
    const fill = pick.parentElement.querySelector("button[name=read]");
    if (!fill) return;
    // Another bill: nothing of the one filled in before may stay. Emails and notes do, since someone typed them.
    if (document.querySelector(".doubts")) {
      for (const field of fill.form.querySelectorAll("input:not([type=hidden])")) if (!field.closest("#files")) field.value = "";
    }
    // With someone's own key the text would leave this computer, so that stays a click.
    if (fill.form.elements.to.value) said.textContent = "Read. Now press “" + fill.textContent + "”.";
    else fill.form.requestSubmit(fill);
  } catch (problem) {
    said.textContent = problem.message;
  }
});

// Says that it is filling in, and stops a second click.
let filling = false;
window.addEventListener("pageshow", () => { filling = false; });
document.querySelector("button[name=read]").form.addEventListener("submit", (event) => {
  if (filling) return event.preventDefault();
  if (event.submitter?.name !== "read") return;
  filling = true;
  document.querySelector(".pdf [role=status]").textContent = "The AI is filling in the form. This can take a minute…";
});
