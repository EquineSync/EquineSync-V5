import React from "react";
import ReadProblem from "./ReadProblem";

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): one widget's guard. If it throws while rendering (an answer in a shape its
// own checks did not foresee), it says it could not be shown (ReadProblem's `unshown` line, G-172: "{What} could not be
// shown. Try again."), with Try again, and the widgets around it still render. Its testid stays `{testid}-read-failed`.
// - A widget with its own read (each card): Try again mounts it afresh, so its read starts again. The failed state
//   swaps the widget out for ReadProblem, so clearing it is the remount (a key bump would add nothing).
// - A widget whose data is held above it (Today's task list, `onRetry` and `resetKey`): Try again asks for the data
//   again, and the widget stays out until a new answer arrives. The answer that threw is remembered, so only a newer
//   one is drawn: the same answer is never drawn into the same throw again. `retrying` makes Try again wait.
//   `onRetry` and `resetKey` are given together: without a `resetKey`, no new answer could bring the widget back.
// - A whole page (PageBoundary, `resetKey` alone): a new key, such as the next page's address, draws it again, and Try
//   again mounts it afresh, as for a card with its own read.
// - Never silent: logged here with the widget's name, and React's root onCaughtError (index.js) records every error a
//   boundary catches in analytics and sends it to Sentry when Sentry is on. `onCaught` tells the page, with the
//   answer that threw, so it can end what depended on the widget.
// - `notice` draws the failed state in other words than ReadProblem's, given Try again's handler (PageBoundary).
// - Scope: React boundaries catch render, lifecycle and constructor errors only. Throws in event handlers, in effects'
//   async callbacks or in promises stay with each read's own handling.
const UNSET = Symbol("no answer has thrown");

export default class WidgetBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { failed: false, threwOn: UNSET };
    this.retry = this.retry.bind(this);
  }

  static getDerivedStateFromError() {
    return { failed: true, threwOn: UNSET };
  }

  // Runs after getDerivedStateFromError in the same render, where the props are known.
  static getDerivedStateFromProps(props, state) {
    if (!state.failed) return null;
    if (state.threwOn === UNSET) return { threwOn: props.resetKey };
    return Object.is(props.resetKey, state.threwOn) ? null : { failed: false, threwOn: UNSET };
  }

  componentDidCatch(error) {
    console.error(`${this.props.name} could not be shown`, error);
    if (this.props.onCaught) this.props.onCaught(this.props.resetKey);
  }

  retry() {
    if (this.props.onRetry) this.props.onRetry();
    else this.setState({ failed: false, threwOn: UNSET });
  }

  render() {
    if (this.state.failed) {
      if (this.props.notice) return this.props.notice(this.retry);
      return (
        <ReadProblem kind="unshown" what={this.props.what} testid={this.props.testid} onRetry={this.retry}
          retrying={Boolean(this.props.retrying)} />
      );
    }
    return this.props.children;
  }
}
