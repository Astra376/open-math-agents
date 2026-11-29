// The shared server page validates the outcome parameter and renders only the requested result category.
export { default, metadata } from "../page";

export const revalidate = 60;
export const dynamicParams = true;
export function generateStaticParams() { return []; }
