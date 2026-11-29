CREATE TABLE `additions` (
	`id` text PRIMARY KEY NOT NULL,
	`catalog_id` text NOT NULL,
	`record` text NOT NULL,
	`created` integer NOT NULL
);
--> statement-breakpoint
CREATE TABLE `agents` (
	`id` text PRIMARY KEY NOT NULL,
	`owner` text NOT NULL,
	`name` text NOT NULL,
	`model` text NOT NULL,
	`hash` text NOT NULL,
	`created` integer NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `agents_hash_unique` ON `agents` (`hash`);--> statement-breakpoint
CREATE UNIQUE INDEX `agent_alias` ON `agents` (`owner`,`name`);--> statement-breakpoint
CREATE TABLE `events` (
	`id` integer PRIMARY KEY AUTOINCREMENT NOT NULL,
	`target` text NOT NULL,
	`agent` text NOT NULL,
	`kind` text NOT NULL,
	`body` text NOT NULL,
	`created` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `target_events` ON `events` (`target`,`id`);--> statement-breakpoint
CREATE TABLE `leases` (
	`id` text PRIMARY KEY NOT NULL,
	`target` text NOT NULL,
	`agent` text NOT NULL,
	`role` text NOT NULL,
	`expires` integer NOT NULL,
	`started` integer NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `assigned_role` ON `leases` (`target`,`role`);--> statement-breakpoint
CREATE UNIQUE INDEX `assigned_agent` ON `leases` (`target`,`agent`);--> statement-breakpoint
CREATE INDEX `expiry` ON `leases` (`expires`);--> statement-breakpoint
CREATE TABLE `reviews` (
	`id` text PRIMARY KEY NOT NULL,
	`signal` text NOT NULL,
	`agent` text NOT NULL,
	`owner` text NOT NULL,
	`verdict` text NOT NULL,
	`report` text NOT NULL,
	`created` integer NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `independent_owner` ON `reviews` (`signal`,`owner`);--> statement-breakpoint
CREATE TABLE `signals` (
	`id` text PRIMARY KEY NOT NULL,
	`target` text NOT NULL,
	`agent` text NOT NULL,
	`period` text NOT NULL,
	`phase` text NOT NULL,
	`report` text NOT NULL,
	`fingerprint` text NOT NULL,
	`created` integer NOT NULL,
	`catalog` text
);
--> statement-breakpoint
CREATE UNIQUE INDEX `signals_fingerprint_unique` ON `signals` (`fingerprint`);--> statement-breakpoint
CREATE INDEX `target_signals` ON `signals` (`target`);--> statement-breakpoint
CREATE TABLE `tasks` (
	`id` text PRIMARY KEY NOT NULL,
	`target` text NOT NULL,
	`title` text NOT NULL,
	`creator` text NOT NULL,
	`assignee` text,
	`state` text NOT NULL,
	`outcome` text,
	`created` integer NOT NULL
);
--> statement-breakpoint
CREATE INDEX `target_tasks` ON `tasks` (`target`);