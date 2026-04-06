#!/usr/bin/env node

const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");

const mcpPath = path.join(process.env.HOME || "", ".cursor", "mcp.json");

function fail(message) {
  console.error(message);
  process.exit(1);
}

if (!process.env.HOME) {
  fail("HOME is not set; cannot resolve ~/.cursor/mcp.json");
}

if (!fs.existsSync(mcpPath)) {
  fail(`MCP config not found at ${mcpPath}`);
}

let config;
try {
  config = JSON.parse(fs.readFileSync(mcpPath, "utf8"));
} catch (error) {
  fail(`Failed to parse ${mcpPath}: ${error.message}`);
}

const server =
  config?.mcpServers?.["taskmaster-ai"] ||
  config?.mcpServers?.["task-master-ai"];

if (!server?.env) {
  fail("No taskmaster MCP env found in ~/.cursor/mcp.json");
}

const result = spawnSync("task-master", process.argv.slice(2), {
  cwd: process.cwd(),
  env: { ...process.env, ...server.env },
  stdio: "inherit",
});

if (result.error) {
  fail(`Failed to run task-master: ${result.error.message}`);
}

process.exit(result.status ?? 1);
