// Says that it is working, and stops a second click. The form works without this.
document.querySelector(".ask")?.addEventListener("submit", (event) => {
  const button = event.target.querySelector("button");
  button.textContent = button.dataset.busy;
  button.disabled = true;
});

// A link to a file opens it.
for (const link of document.querySelectorAll('a[href^="#file-"]')) {
  link.addEventListener("click", () => { document.querySelector(link.hash).open = true; });
}
