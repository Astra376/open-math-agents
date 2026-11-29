CREATE TABLE `audits` (
	`signal` text PRIMARY KEY NOT NULL,
	`status` text NOT NULL,
	`actual` text NOT NULL,
	`size` integer NOT NULL,
	`created` integer NOT NULL
);
