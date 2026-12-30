import React from "react";

export interface ErrorBoundaryProps {
  scope?: "app" | "pane" | "modal";
  label?: string;
  resetKey?: string | number | null;
  onReset?: () => void;
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    const msg =
      error instanceof Error
        ? error.message || error.name
        : typeof error === "string"
        ? error
        : "发生未知渲染异常";
    return { hasError: true, message: msg };
  }

  componentDidCatch(error: unknown, info: React.ErrorInfo): void {
    try {
      // Keep lightweight console diagnostic without crashing headless test runners
      if (typeof console !== "undefined" && typeof console.error === "function") {
        console.error(`[ErrorBoundary:${this.props.scope || "pane"}:${this.props.label || "ui"}]`, error, info?.componentStack);
      }
    } catch {
      // ignore logging failures
    }
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, message: "" });
    }
  }

  private handleRetry = (): void => {
    this.setState({ hasError: false, message: "" });
    try {
      this.props.onReset?.();
    } catch {
      // ignore callback failures
    }
  };

  render(): React.ReactNode {
    if (!this.state.hasError) {
      return this.props.children;
    }

    const scope = this.props.scope || "pane";
    const title = this.props.label ? `${this.props.label}暂时遇到渲染异常` : "界面区域暂时遇到渲染异常";
    const isApp = scope === "app";
    const isModal = scope === "modal";

    return (
      <div
        role="alert"
        data-testid={`error-boundary-${scope}`}
        style={{
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          gap: 10,
          padding: isApp ? 32 : 20,
          minHeight: isApp ? "100vh" : isModal ? 180 : 140,
          width: "100%",
          boxSizing: "border-box",
          textAlign: "center",
          background: isApp ? "var(--bg-app, #090a0d)" : "var(--bg-panel, #101218)",
          color: "var(--ink, #f6f8fc)",
          borderRadius: isApp ? 0 : 14,
          border: isApp ? "none" : "1px solid var(--border-strong, rgba(255,255,255,0.12))",
        }}
      >
        <div style={{ fontSize: isApp ? 16 : 13.5, fontWeight: 600 }}>{title}</div>
        {this.state.message && (
          <div
            style={{
              maxWidth: 460,
              fontSize: 12,
              lineHeight: 1.5,
              color: "var(--ink-2, #9ba3b4)",
              wordBreak: "break-word",
            }}
          >
            {this.state.message}
          </div>
        )}
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 4 }}>
          <button
            type="button"
            className="btn btn-primary sm"
            onClick={this.handleRetry}
          >
            重试渲染
          </button>
          {isApp && (
            <button
              type="button"
              className="btn btn-ghost sm"
              onClick={() => window.location.reload()}
            >
              重新加载界面
            </button>
          )}
        </div>
      </div>
    );
  }
}
