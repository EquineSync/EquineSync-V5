import React from "react";
import ReadProblem from "./ReadProblem";

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): one widget's guard. If it throws while rendering (an answer in a shape its
// own checks did not foresee), it shows its failed-read state in ReadProblem's words, with Try again, and the widgets
// around it still render.
// - Try again remounts the widget, so its own read starts again rather than drawing the same answer into the same
//   throw: the failed state swaps the widget out for ReadProblem, so clearing it mounts the widget afresh (a key bump
//   would add nothing). `onRetry` reads again where the data is held above it (Today's task list).
// - A new `resetKey` (a new answer from above) brings it back without Try again.
// - Never silent: logged here with the widget's name, and React's root onCaughtError (index.js) records every error a
//   boundary catches in analytics and sends it to Sentry when Sentry is on.
// - Scope: React boundaries catch render, lifecycle and constructor errors only. Throws in event handlers, in effects'
//   async callbacks or in promises stay with each read's own handling.
export default class WidgetBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { failed: false };
    this.retry = this.retry.bind(this);
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error) {
    console.error(`${this.props.name} could not be shown`, error);
  }

  componentDidUpdate(previous) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) {
      this.setState({ failed: false });
    }
  }

  retry() {
    if (this.props.onRetry) this.props.onRetry();
    this.setState({ failed: false });
  }

  render() {
    if (this.state.failed) {
      return <ReadProblem kind="failed" what={this.props.what} testid={this.props.testid} onRetry={this.retry} />;
    }
    return this.props.children;
  }
}
