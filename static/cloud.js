(() => {
  const panel = document.getElementById("cloud-panel");
  const sites = document.getElementById("cloud-sites");
  const message = document.getElementById("cloud-message");
  let busy = false;
  async function change(site, action, account, extra = {}) {
    if (busy) return;
    busy = true;
    const tab = action === "connect" ? window.open("about:blank", "_blank") : null;
    if (tab) tab.opener = null;
    message.textContent = "Working…";
    try {
      if (!tab && action === "connect") throw Error("Allow the sign-in popup first.");
      const res = await fetch("/api/cloud/" + site + "/" + action, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({account,...extra})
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
      document.getElementById("due-card").hidden = true;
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
        box.className = "platform-box";
        function button(label, action, extra = {}, parent = box) {
          const btn = document.createElement("button");
          btn.textContent = label;
          btn.onclick = () => change(site, action, input.value, {handle:info.handle,...extra});
          parent.append(btn);
        }
        if (info.state === "off") {
          box.append(input);
          button("Connect", "connect");
        } else {
          if (["login","active"].includes(info.state)) {
            const active = info.state === "active";
            const note = document.createElement("p");
            note.textContent = active ? (info.running ? "Current mode · " : "Autopilot paused · ") +
              (info.mode === "auto" ? "Fully automatic" : "Approval required") : "Verify your login and choose a mode";
            box.append(note);
            for (const [mode,label] of [["approval","Require approval"],["auto","Fully automatic"]]) {
              if (active && mode === info.mode) continue;
              const btn = document.createElement("button");
              btn.textContent = active ? "Switch to " + (mode === "auto" ? "automatic" : "approval") : label;
              btn.onclick = () => {
                if (mode === "auto" && !confirm("Allow automatic reposts from @" + info.handle +
                    "? Eligible queued clips can repost without another approval.")) return;
                change(site,active ? "mode" : "enable","",{handle:info.handle,mode});
              };
              box.append(btn);
            }
            if (info.mode === "approval" && active && !info.pending.length) {
              const empty = document.createElement("p");
              empty.textContent = "No eligible clips waiting.";
              box.append(empty);
            }
            for (const row of info.pending) {
              const item = document.createElement("div");
              item.className = "clip-review";
              const link = document.createElement("a");
              link.href = row.url;
              link.target = "_blank";
              link.rel = "noopener noreferrer";
              link.textContent = "View original #" + row.id + " ↗";
              const time = document.createElement("p");
              time.textContent = (row.approved ? "Approved · " : "Waiting · ") + new Date(row.due * 1000).toLocaleString();
              item.append(link,time);
              button(row.approved ? "Revoke approval" : "Approve repost",row.approved ? "revoke" : "approve",row,item);
              box.append(item);
            }
          }
          button("Disconnect", "disconnect");
        }
        sites.append(box);
      }
    } catch { message.textContent = "Could not read account status."; }
  }
  refresh();
  setInterval(refresh, 30000);
})();
