// Owner sign-in: trades the admin password for a sign-in cookie, then opens Settings.
const $ = (s) => document.querySelector(s);

fetch("/api/me", { cache: "no-store" }).then((r) => r.json()).then((me) => {
  if (me.admin) location.replace("/settings");
  else if (!me.password_set) {
    $("#signin-note").textContent = "No admin password is set yet. At home, open the dashboard by the server's own address (http://<server-ip>:<port>, not through a proxy or a web address), then set one in Settings under Visitors & sign-in.";
    $("#signin").hidden = true;
  }
}).catch(() => {});

$("#signin").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#signin-msg");
  msg.textContent = "";
  try {
    const r = await fetch("/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("#password").value }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${r.status}`);
    location.replace("/settings");
  } catch (err) {
    msg.textContent = err.message;
    $("#password").select();
  }
});
