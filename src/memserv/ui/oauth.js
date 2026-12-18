(function () {
  const $ = (id) => document.getElementById(id);
  const q = Object.fromEntries(new URLSearchParams(location.search));

  async function load() {
    const r = await fetch("/v1/oauth/request?" + new URLSearchParams(q));
    const d = await r.json();
    if (!r.ok) { $("state").textContent = d.error_description || "This request is not valid."; $("state").className = "err"; return; }
    $("state").textContent = "";
    $("who").textContent = d.client_name;
    $("act").classList.remove("hidden");
  }

  $("go").addEventListener("click", async () => {
    $("err").textContent = "";
    if (!$("key").value.trim() || !$("email").value.trim()) { $("err").textContent = "Enter your email and passphrase first."; return; }
    const r = await fetch("/v1/oauth/approve", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...q, email: $("email").value.trim(), passphrase: $("key").value }) });
    const d = await r.json();
    $("key").value = "";
    if (!r.ok) { $("err").textContent = d.error_description || "Could not connect."; return; }
    $("act").classList.add("hidden");
    $("state").textContent = "Connected. Taking you back ...";
    location.href = d.redirect;
  });
  [$("key"), $("email")].forEach((f) => f.addEventListener("keydown", (e) => { if (e.key === "Enter") $("go").click(); }));
  load().catch(() => { $("state").textContent = "Could not reach the server."; });
})();
