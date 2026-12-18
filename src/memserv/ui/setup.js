(function () {
  const nonce = location.pathname.split("/").filter(Boolean).pop();
  const $ = (id) => document.getElementById(id);
  const show = (id, on) => $(id).classList.toggle("hidden", !on);

  async function load() {
    const r = await fetch("/v1/setup/" + encodeURIComponent(nonce));
    const d = await r.json();
    if (!r.ok) { $("state").textContent = d.error || "This link does not work."; $("state").className = "err"; return; }
    $("state").textContent = "Hello " + d.name + ". One step before you start.";
    $("p1").placeholder = "Your passphrase (at least " + d.min_length + " characters)";
    show("act", true);
  }

  $("go").addEventListener("click", async () => {
    $("err").textContent = "";
    const r = await fetch("/v1/setup/" + encodeURIComponent(nonce), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ passphrase: $("p1").value, again: $("p2").value }),
    });
    const d = await r.json();
    if (!r.ok) { $("err").textContent = d.error || "Could not save."; return; }
    $("p1").value = ""; $("p2").value = "";
    show("act", false);
    $("done").textContent = "Saved. You are all set, " + d.name + ". ";
    const a = document.createElement("a"); a.href = "/ui/company.html"; a.textContent = "Open the company map";
    $("done").appendChild(a);
    show("done", true);
  });
  load().catch(() => { $("state").textContent = "Could not reach the server."; });
})();
