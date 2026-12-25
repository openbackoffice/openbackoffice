import { Component, ErrorInfo, ReactNode } from "react";
import { Link } from "react-router-dom";

// Route-level error boundary: a render error in one page shows a recovery card
// instead of a blank white screen taking down the whole app.

interface Props { children: ReactNode }
interface State { hasError: boolean }

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false };

  static getDerivedStateFromError(): State {
    return { hasError: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // eslint-disable-next-line no-console
    console.error("Route error boundary caught:", error, info);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="max-w-lg mx-auto py-16 text-center space-y-3">
          <p className="text-sm text-gray-700">Something went wrong on this page.</p>
          <div className="flex items-center justify-center gap-3 text-sm">
            <button
              onClick={() => this.setState({ hasError: false })}
              className="text-accent-600 hover:underline"
            >
              Try again
            </button>
            <Link to="/" className="text-gray-400 hover:text-gray-700">Back to dashboard</Link>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
