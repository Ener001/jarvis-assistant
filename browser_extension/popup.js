const st = document.getElementById("st");
function show() {
  chrome.runtime.sendMessage({type: "status"}, (r) => {
    const on = r && r.connected;
    st.textContent = on ? "● Connected to Jarvis" : (r && r.hasToken ? "Not connected (is Jarvis running?)" : "Not paired yet");
    st.className = on ? "on" : "";
  });
}
document.getElementById("save").onclick = () => {
  const t = document.getElementById("tok").value.trim();
  if (!t) return;
  chrome.runtime.sendMessage({type: "set_token", token: t}, () => setTimeout(show, 800));
};
show();
setInterval(show, 1500);
