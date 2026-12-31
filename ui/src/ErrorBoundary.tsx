import { Component, type ReactNode } from "react";
import { tr } from "./i18n";

/** Ошибка отрисовки одной страницы не должна гасить весь дашборд: показываем её и даём уйти на другую вкладку. */
export class ErrorBoundary extends Component<{ children: ReactNode; resetKey?: string }, { error?: Error }> {
  state: { error?: Error } = {};
  static getDerivedStateFromError(error: Error) { return { error }; }
  componentDidUpdate(prev: { resetKey?: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: undefined });
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="panel">
        <h2>{tr("Страница не отрисовалась")}</h2>
        <div className="err">{this.state.error.message}</div>
        <div className="dim small" style={{ marginTop: 8 }}>{tr("Остальные вкладки работают. Подробности — в консоли браузера (F12).")}</div>
        <button className="btn" style={{ marginTop: 8 }} onClick={() => this.setState({ error: undefined })}>{tr("Попробовать снова")}</button>
      </div>
    );
  }
}
