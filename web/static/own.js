// "Add" buttons copy the first row, emptied. Without scripts the form still works with the rows shown.
for (const button of document.querySelectorAll("[data-add]")) {
  button.hidden = false;
  button.addEventListener("click", () => {
    const list = document.getElementById(button.dataset.add);
    const row = list.firstElementChild.cloneNode(true);
    for (const field of row.querySelectorAll("input, textarea")) field.value = "";
    for (const choice of row.querySelectorAll("select")) choice.selectedIndex = 0;
    for (const said of row.querySelectorAll("[role=status]")) said.textContent = "";
    list.append(row);
    row.querySelector("input, select, textarea").focus();
  });
}
