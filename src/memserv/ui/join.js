(function () {
  const nonce = location.pathname.split("/").filter(Boolean).pop();
  const $ = (id) => document.getElementById(id);
  const show = (id, on) => $(id).classList.toggle("hidden", !on);

  async function load() {
    const r = await fetch("/v1/join/" + encodeURIComponent(nonce));
    const d = await r.json();
    if (!r.ok) { $("state").textContent = d.error || "This link does not work."; $("state").className = "err"; return; }
    $("state").textContent = "You have been invited.";
    $("p1").placeholder = "Your passphrase (at least " + d.min_length + " characters)";
    show("act", true);
  }

  async function submit() {
    $("err").textContent = "";
    const r = await fetch("/v1/join/" + encodeURIComponent(nonce), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: $("name").value, email: $("email").value, passphrase: $("p1").value, again: $("p2").value }),
    });
    const d = await r.json();
    if (!r.ok) { $("err").textContent = d.error || "Could not join."; return; }
    $("p1").value = ""; $("p2").value = "";
    show("act", false);
    $("done").textContent = "Welcome, " + d.name + ". Next, open ChatGPT or Claude: the company memory connector is already there. Approve it with your email and passphrase. ";
    const a = document.createElement("a"); a.href = "/ui/company.html"; a.textContent = "Or look at the company map now";
    $("done").appendChild(a);
    show("done", true);
  }
  $("go").addEventListener("click", submit);
  ["name", "email", "p1", "p2"].forEach((i) => $(i).addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); }));
  load().catch(() => { $("state").textContent = "Could not reach the server."; });
})();
