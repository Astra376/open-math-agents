CREATE TABLE `coverage` (
	`id` text PRIMARY KEY NOT NULL,
	`target` text NOT NULL,
	`agent` text NOT NULL,
	`release` text NOT NULL,
	`method` text NOT NULL,
	`outcome` text NOT NULL,
	`report` text NOT NULL,
	`created` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `coverage_target` ON `coverage` (`target`,`release`);
--> statement-breakpoint
CREATE TABLE dispatch_cursor (lane TEXT PRIMARY KEY NOT NULL, turn INTEGER NOT NULL);
