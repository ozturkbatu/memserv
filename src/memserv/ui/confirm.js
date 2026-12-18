(function () {
  const nonce = location.pathname.split("/").filter(Boolean).pop();
  const $ = (id) => document.getElementById(id);
  const show = (id, on) => $(id).classList.toggle("hidden", !on);

  async function load() {
    const r = await fetch("/v1/confirm/" + encodeURIComponent(nonce));
    const d = await r.json();
    if (!r.ok) { $("state").textContent = d.error || "This link does not work."; $("state").className = "err"; return; }
    $("state").textContent = "Proposed by " + d.requested_by + " for " + d.business + ", version " + d.version + ". Nothing is in force until you confirm.";
    $("doc").innerHTML = window.mdRender(d.content);
    show("doc", true); show("act", true);
  }

  $("go").addEventListener("click", async () => {
    $("err").textContent = "";
    if (!$("key").value.trim() || !$("email").value.trim()) { $("err").textContent = "Enter your email and passphrase first."; return; }
    const r = await fetch("/v1/confirm/" + encodeURIComponent(nonce), {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("email").value.trim(), key: $("key").value.trim() }),
    });
    const d = await r.json();
    $("key").value = "";
    if (!r.ok) { $("err").textContent = d.error || "Could not confirm."; return; }
    show("act", false);
    $("done").textContent = "Confirmed by " + d.confirmed_by + ". Every agent now reads this at the start of its sessions. Opening your company map in a moment ...";
    const a = document.createElement("a"); a.href = "/ui/company.html"; a.textContent = "Open the company map now";
    $("done").appendChild(document.createElement("br")); $("done").appendChild(a);
    setTimeout(() => { location.href = "/ui/company.html"; }, 3500);
    show("done", true);
  });

  [$("key"), $("email")].forEach((f) => f.addEventListener("keydown", (e) => { if (e.key === "Enter") $("go").click(); }));
  load().catch(() => { $("state").textContent = "Could not reach the server."; });
})();
