fetch("/pilot/demo", { cache: "no-store" }).then((response) => {
  if (response.ok) document.querySelector("#portfolio-demo").hidden = false;
}).catch(() => {});
