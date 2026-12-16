function startupHint() {
  const platform = navigator.userAgentData?.platform || navigator.platform || "";
  if (/^Win/i.test(platform)) return "请双击项目的 scripts 目录里的「启动研析.cmd」，保留启动窗口，再重试。";
  if (/^Mac/i.test(platform)) return "请双击项目的 scripts 目录里的「启动研析.command」，保留启动窗口，再重试。";
  return "请在项目目录运行 .venv/bin/python -m backend.workbench --open 后重试。";
}

// Distinguish a stopped workbench from an error returned by a running service.
export async function localFetch(path, options) {
  try {
    return await fetch(path, options);
  } catch (error) {
    if (error.name === "AbortError") throw error;
    const hint = location.port === "8780" ? startupHint() : "请重新启动本地服务后重试。";
    throw new Error("无法连接研析。" + hint);
  }
}
