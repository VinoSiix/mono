-- Mono shell bridge: watches a small request file and dispatches prompts to
-- agent blocks atomically with cx.agents:try_ask (the safe, queue-aware path),
-- instead of injecting keys into another pane.
local tern = require("tern")

-- Resolve the bridge dir from the user's home so the plugin works from any
-- checkout location (install.sh creates the same directory).
local home = ""
do
	local ok, h = pcall(tern.getenv, "HOME")
	if ok and type(h) == "string" then
		home = h
	end
end
local DIR = (home ~= "" and home or "/tmp") .. "/.local/state/mono/bridge"
local REQ = DIR .. "/req.json"
local RESP = DIR .. "/resp.json"

local busy = false
local lastId = nil
local pollFails = 0

pcall(tern.fs.mkdir, DIR)

local function tick(cx)
	if busy then
		return
	end
	local exists = pcall(tern.fs.exists, REQ)
	if not exists then
		return
	end
	local ok, raw = pcall(tern.fs.read, REQ, 131072)
	if not ok or type(raw) ~= "string" or raw == "" then
		return
	end
	local okj, req = pcall(tern.json.decode, raw)
	if not okj or type(req) ~= "table" or type(req.id) ~= "string" or req.id == lastId then
		return
	end
	lastId = req.id
	busy = true
	pcall(tern.fs.remove, REQ)

	local result
	local okc, err = pcall(function()
		local action = type(req.action) == "string" and req.action or "ask"
		if action == "interrupt" then
			cx.agents:interrupt(req.pane)
			result = { id = req.id, ok = true, status = "interrupted" }
		else
			local r = cx.agents:try_ask(req.pane, req.text)
			result = {
				id = req.id,
				ok = true,
				status = (type(r) == "table" and r.status) or "accepted",
			}
		end
	end)
	if not okc then
		-- first line only: Luau errors carry a multi-line stack traceback
		-- that Tern's bridge round-trip otherwise shows verbatim in the UI
		local msg = tostring(err)
		result = { id = req.id, ok = false, error = (msg:match("^[^\n]*") or msg) }
	end
	pcall(tern.fs.write, RESP, tern.json.encode(result))
	busy = false
end

local function schedule()
	tern.timer(120, function(cx)
		local ok, err = pcall(tick, cx)
		if not ok then
			pollFails = pollFails + 1
			if pollFails == 3 then
				pcall(tern.fs.write, RESP, tern.json.encode({
					id = "",
					ok = false,
					error = "bridge tick: " .. tostring(err),
				}))
			end
		else
			pollFails = 0
		end
		schedule()
	end)
end

schedule()
