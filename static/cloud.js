(() => {
  const panel = document.getElementById("cloud-panel");
  const sites = document.getElementById("cloud-sites");
  const message = document.getElementById("cloud-message");
  let busy = false;
  async function change(site, action, account) {
    if (busy) return;
    busy = true;
    const tab = action === "connect" ? window.open("about:blank", "_blank") : null;
    if (tab) tab.opener = null;
    message.textContent = "Working…";
    try {
      if (!tab && action === "connect") throw Error("Allow the sign-in popup first.");
      const res = await fetch("/api/cloud/" + site + "/" + action, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({account})
      });
      const result = await res.json();
      if (!res.ok) throw Error(result.detail || "Sign in again.");
      if (tab) tab.location.replace(result.live);
      message.textContent = tab ? "Sign in in the new tab, then return to enable." : "Updated.";
    } catch (e) {
      if (tab) tab.close();
      message.textContent = e.message;
    } finally {
      busy = false;
      refresh();
    }
  }
  async function refresh() {
    try {
      const response = await fetch("/api/cloud", {cache:"no-store"});
      if (!response.ok) return;
      const data = await response.json();
      panel.hidden = false;
      if (busy || sites.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;
      sites.replaceChildren();
      for (const [site, info] of Object.entries(data)) {
        const box = document.createElement("div");
        const title = document.createElement("h3");
        title.textContent = site + " · " + info.state + (info.handle ? " @" + info.handle : "");
        box.append(title);
        const input = document.createElement("input");
        input.placeholder = "@creator";
        input.setAttribute("aria-label", site + " account handle");
        function button(label, action) {
          const btn = document.createElement("button");
          btn.textContent = label;
          btn.onclick = () => change(site, action, input.value);
          box.append(btn);
        }
        if (info.state === "off") {
          box.append(input);
          button("Connect", "connect");
        } else {
          if (info.state === "login") button("Verify and enable automatic reposts", "enable");
          button("Disconnect", "disconnect");
        }
        sites.append(box);
      }
    } catch { message.textContent = "Could not read account status."; }
  }
  refresh();
  setInterval(refresh, 30000);
})();
