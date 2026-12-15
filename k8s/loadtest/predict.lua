-- wrk script: every request is a prediction (POST /api/v1/patients/<id>/assessments with the 450 features).
-- wrk always sends as fast as it can. With TARGET_RPM the connections pause between requests, so that all together
-- they send about that many requests per minute; without it, wrk looks for the maximum throughput.
-- Files in /work written by prepare.py: token, requests (one "<path><TAB><body>" per line).

local paths, bodies, n = {}, {}, 0
for line in io.lines("/work/requests") do
  n = n + 1
  paths[n], bodies[n] = line:match("^(%S+)\t(.+)$")
end
local token = io.open("/work/token"):read("*l")
local headers = { ["Authorization"] = "Bearer " .. token, ["Content-Type"] = "application/json" }

local rpm = tonumber(os.getenv("TARGET_RPM") or "0")
local connections = tonumber(os.getenv("CONNECTIONS") or "1")

local threads = {}
function setup(thread)
  thread:set("seed", #threads + 1)
  table.insert(threads, thread)
end

function init(args)
  math.randomseed(os.time() + seed)
  codes = ""            -- "200=12 429=3": wrk can read back only strings and numbers from the threads
  count = {}
end

function request()
  local i = math.random(n)
  return wrk.format("POST", paths[i], headers, bodies[i])
end

if rpm > 0 then
  local interval = connections * 60000 / rpm
  function delay()      -- random, so that the connections do not move together
    return math.floor(interval * (0.5 + math.random()))
  end
end

function response(status)
  count[status] = (count[status] or 0) + 1
  local parts = {}
  for code, c in pairs(count) do parts[#parts + 1] = code .. "=" .. c end
  codes = table.concat(parts, " ")
end

function done(summary, latency, requests)
  local total = {}
  for _, thread in ipairs(threads) do
    for code, c in (thread:get("codes") or ""):gmatch("(%d+)=(%d+)") do
      total[code] = (total[code] or 0) + tonumber(c)
    end
  end
  local seconds, ok = summary.duration / 1e6, total["201"] or 0
  io.write("\n--- summary ---\n")
  io.write(string.format("requests      %d in %.0f s = %.0f per minute\n", summary.requests, seconds,
                         summary.requests / seconds * 60))
  for code, c in pairs(total) do io.write(string.format("HTTP %s      %d\n", code, c)) end
  local e = summary.errors
  io.write(string.format("socket errors connect %d, read %d, write %d, timeout %d\n", e.connect, e.read, e.write,
                         e.timeout))
  io.write(string.format("successful    %.3f%%\n", 100 * ok / math.max(1, summary.requests + e.connect + e.timeout)))
  io.write(string.format("latency ms    p50 %.1f  p95 %.1f  p99 %.1f  max %.1f\n", latency:percentile(50) / 1000,
                         latency:percentile(95) / 1000, latency:percentile(99) / 1000, latency.max / 1000))
end
