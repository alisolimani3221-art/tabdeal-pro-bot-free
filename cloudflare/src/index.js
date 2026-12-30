import { DurableObject } from "cloudflare:workers";
import worker from "./worker.js";
import { createBtcCandleDurableObjectClass } from "./durable-object.js";

export default worker;
export const BtcCandleDurableObject = createBtcCandleDurableObjectClass(DurableObject);
