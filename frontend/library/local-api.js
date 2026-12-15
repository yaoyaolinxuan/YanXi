// Distinguish a stopped workbench from an error returned by a running service.
export async function localFetch(path, options) {
  try {
    return await fetch(path, options);
  } catch (error) {
    if (error.name === "AbortError") throw error;
    const hint = location.port === "8780"
      ? "请双击项目目录里的「启动研析.cmd」，保留启动窗口，再重试。"
      : "请重新启动本地服务后重试。";
    throw new Error("无法连接研析。" + hint);
  }
}
