const $ = (id) => document.getElementById(id);
let state, room = "", socket;
const unread = {};

async function api(url, body) {
  const options = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check what you typed");
  return data;
}

const dmRoom = (name) => "dm:" + [state.me, name].sort().join(":");

async function load() {
  try { state = await api("/api/me"); }
  catch { $("auth").hidden = false; return; }
  $("auth").hidden = true;
  $("app").hidden = false;
  $("me").textContent = state.me;
  draw();
  if (!socket) connect();
}

function item(label, id, online) {
  const li = document.createElement("li");
  const button = document.createElement("button");
  button.textContent = label + (unread[id] ? ` (${unread[id]})` : "");
  button.className = (id === room ? "active " : "") + (online ? "online" : "");
  button.onclick = () => open(id, label);
  li.append(button);
  return li;
}

function draw() {
  $("groups").replaceChildren(...state.groups.map((g) => item(g.name, "g:" + g.id)));
  $("people").replaceChildren(...state.people.map((p) => item(p.name, dmRoom(p.name), p.online)));
}

// textContent (never innerHTML) stops messages from running as code
function show(message) {
  const div = document.createElement("div");
  div.className = "msg" + (message.sender === state.me ? " mine" : "");
  const time = new Date(message.at).toLocaleString([], { dateStyle: "short", timeStyle: "short" });
  const small = document.createElement("small");
  small.textContent = `${message.sender} · ${time}`;
  div.append(message.text, small);
  $("messages").append(div);
  $("messages").scrollTop = $("messages").scrollHeight;
}

async function open(id, label) {
  room = id;
  delete unread[id];
  $("title").textContent = label;
  draw();
  const history = await api("/api/messages?room=" + encodeURIComponent(id));
  if (room !== id) return;
  $("messages").replaceChildren();
  history.forEach(show);
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${scheme}://${location.host}/ws`);
  socket.onopen = async () => {
    await load(); // refresh anything missed while disconnected
    if (room) open(room, $("title").textContent);
  };
  socket.onmessage = async (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "presence") {
      const person = state.people.find((p) => p.name === data.user);
      if (person) { person.online = data.online; draw(); } else if (data.user !== state.me) load();
    } else if (data.type === "refresh") {
      load();
    } else {
      if (data.room === room) show(data);
      else unread[data.room] = (unread[data.room] || 0) + 1;
      if (data.sender !== state.me && (document.hidden || data.room !== room) && window.Notification?.permission === "granted") {
        new Notification(data.sender, { body: data.text });
      }
      draw();
    }
  };
  socket.onclose = () => setTimeout(connect, 2000);
}

$("auth").onsubmit = async (event) => {
  event.preventDefault();
  const body = Object.fromEntries(new FormData(event.target));
  try {
    if (event.submitter.value === "register") await api("/api/register", body);
    await api("/api/login", body);
    window.Notification?.requestPermission();
    load();
  } catch (error) { $("error").textContent = error.message; }
};

$("send").onsubmit = (event) => {
  event.preventDefault();
  if (!room || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({ room, text: $("text").value }));
  $("text").value = "";
};

$("new-group").onclick = async () => {
  const name = prompt("Group name");
  const members = name && prompt("Usernames, separated by commas");
  if (!members) return;
  try { await api("/api/groups", { name, members: members.split(",") }); }
  catch (error) { alert(error.message); }
};

$("logout").onclick = async () => {
  await api("/api/logout", {});
  if (socket) { socket.onclose = null; socket.close(); }
  location.reload();
};

load();