// Puts a chosen file's text in the box. Without scripts, pasting still works.
const pick = document.getElementById("pick");
pick.hidden = false;
pick.querySelector("input").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (file) document.querySelector("[name=text]").value = await file.text();
});
