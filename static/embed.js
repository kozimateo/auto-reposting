/* Auto Reposting widget. Add to any page:
   <div id="auto-reposting"></div>
   <script src="__AUTOREPOST_ORIGIN__/embed.js" data-accent="158AF3" async></script> */
(function () {
  var origin = "__AUTOREPOST_ORIGIN__";
  var script = document.currentScript;
  var accent = script && script.getAttribute("data-accent");
  var host = document.getElementById("auto-reposting");
  if (!host) {
    host = document.createElement("div");
    host.id = "auto-reposting";
    (script && script.parentNode ? script.parentNode : document.body).appendChild(host);
  }
  var frame = document.createElement("iframe");
  frame.src =
    origin + "/embed" + (accent && /^[0-9a-fA-F]{6}$/.test(accent) ? "?accent=" + accent : "");
  frame.title = "Submit your clip for a repost";
  frame.loading = "lazy";
  frame.style.cssText = "width:100%;border:0;min-height:600px;background:transparent;";
  host.appendChild(frame);
  window.addEventListener("message", function (e) {
    if (e.origin === origin && e.data && e.data.autorepost === "height") {
      frame.style.height = Math.max(480, e.data.h + 8) + "px";
    }
  });
})();
