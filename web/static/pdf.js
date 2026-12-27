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
  } catch (problem) {
    said.textContent = problem.message;
  }
});
