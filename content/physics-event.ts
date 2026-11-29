import input from "./event.json";

/** An empty problems array disables event routing. */
type PhysicsEvent = {
  title: string;
  summary?: string;
  start: string;
  end: string;
  problems: string[];
  stepsOf: string | string[];
  excludeSteps?: string[];
  payout?: string;
  models?: { preferred?: string[]; note?: string };
};
const event: PhysicsEvent = input;
export default event;
