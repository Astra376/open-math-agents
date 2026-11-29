CREATE TABLE `campaigns` (
	`id` text PRIMARY KEY NOT NULL,
	`title` text NOT NULL,
	`brief` text NOT NULL,
	`targets` text NOT NULL,
	`opens` integer NOT NULL,
	`closes` integer NOT NULL,
	`sponsor` text,
	`rules` text,
	`award` text,
	`created` integer NOT NULL
);
