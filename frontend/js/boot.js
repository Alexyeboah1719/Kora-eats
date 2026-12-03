/* Boot splash: shows once per session on the first page load, then removes itself. */
(function () {
  var b = document.getElementById("kora-boot");
  if (!b) return;
  try {
    if (sessionStorage.getItem("kora.boot")) { b.parentNode.removeChild(b); return; }
    sessionStorage.setItem("kora.boot", "1");
  } catch (e) {}
  setTimeout(function () {
    b.classList.add("kb-hide");
    setTimeout(function () { b.parentNode && b.parentNode.removeChild(b); }, 550);
  }, 3500);
})();
