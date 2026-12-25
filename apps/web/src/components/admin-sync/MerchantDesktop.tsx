import { useEffect, useRef, useState } from "react";
import type RFB from "@novnc/novnc";
import { ApiRequestError, openMerchantDesktop } from "../../api/client";
import { Button } from "../Button";
import { Dialog } from "../Dialog";
import { CalloutBanner } from "../layout";

export function MerchantDesktop() {
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [remaining, setRemaining] = useState<number | null>(null);
  const target = useRef<HTMLDivElement>(null);
  const request = useRef<symbol | null>(null);
  const client = useRef<RFB | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function disconnect() {
    window.clearInterval(timer.current);
    const current = client.current;
    client.current = null;
    current?.disconnect();
  }

  function close() {
    request.current = null;
    disconnect();
    setOpen(false);
  }

  useEffect(() => {
    window.addEventListener("pagehide", close);
    return () => {
      window.removeEventListener("pagehide", close);
      request.current = null;
      disconnect();
    };
  }, []);

  async function connect() {
    if (request.current) return;
    const run = Symbol();
    request.current = run;
    setOpen(true);
    setRemaining(null);
    setMessage("正在连接来客远程桌面…");
    try {
      const { default: Viewer } = await import("@novnc/novnc");
      if (request.current !== run) return;
      const { url, duration } = await openMerchantDesktop();
      if (request.current !== run || !target.current) return;
      const viewer = new Viewer(target.current, url);
      client.current = viewer;
      viewer.scaleViewport = true;
      const deadline = Date.now() + duration * 1000;
      const connectBy = Date.now() + 15000;
      let connected = false;
      function ended(text: string) {
        if (client.current !== viewer) return;
        disconnect();
        setRemaining(null);
        setMessage(text);
      }
      viewer.addEventListener("connect", () => {
        if (client.current !== viewer) return;
        connected = true;
        setRemaining(Math.ceil((deadline - Date.now()) / 1000));
        setMessage("");
      });
      viewer.addEventListener("credentialsrequired", () => ended("远程桌面配置异常，请联系运维人员。"));
      viewer.addEventListener("disconnect", () => ended(
        Date.now() >= deadline - 1000
          ? "本次授权已到期。需要继续时，请重新打开。"
          : "连接已断开。请确认采集浏览器正常且没有正在执行的导出，再重新打开。",
      ));
      timer.current = window.setInterval(() => {
        const seconds = Math.ceil((deadline - Date.now()) / 1000);
        if (!connected && Date.now() >= connectBy) ended("连接超时，请检查采集浏览器状态后再试。");
        else if (seconds <= 0) ended("本次授权已到期。需要继续时，请重新打开。");
        else setRemaining((current) => current === null ? null : seconds);
      }, 1000);
    } catch (error) {
      if (request.current !== run) return;
      disconnect();
      const status = error instanceof ApiRequestError ? error.status : 0;
      setMessage(status === 409
        ? "桌面正在使用，请稍后重试。"
        : status === 401 || status === 403
          ? "请用最高管理员账号重新登录看板后再试。"
          : "暂时无法打开远程桌面，请稍后重试。");
    }
  }

  return (
    <>
      <Button icon="monitor" onClick={() => void connect()} type="button">登录抖音来客</Button>
      <Dialog
        actions={<Button onClick={close} type="button">关闭远程桌面</Button>}
        closeOnBackdrop={false}
        description="按来客提示登录并选择商家。关闭桌面不会退出账号，连接最长 5 分钟。"
        onClose={close}
        open={open}
        panelStyle={{ width: "min(94vw, 98dvh)", maxHeight: "94dvh", gridTemplateRows: "auto minmax(0, 1fr) auto" }}
        title="抖音来客登录"
      >
        {message && <CalloutBanner tone="info" role="status">{message}</CalloutBanner>}
        {remaining !== null && <p className="admin-muted">连接将在 {Math.floor(remaining / 60)} 分 {remaining % 60} 秒后断开</p>}
        <div aria-label="来客远程桌面" ref={target} role="group" style={{ height: remaining === null ? 0 : "min(60dvh, 62vw)", overflow: "hidden" }} />
      </Dialog>
    </>
  );
}
