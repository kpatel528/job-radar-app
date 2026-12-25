// Runs before the page is drawn, so the saved theme never flashes.
document.documentElement.dataset.theme = localStorage.getItem("jr-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
