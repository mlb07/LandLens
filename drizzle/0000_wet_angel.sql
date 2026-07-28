CREATE TABLE `saved_sites` (
	`owner_key` text NOT NULL,
	`site_id` text NOT NULL,
	`payload` text NOT NULL,
	`format_version` integer DEFAULT 1 NOT NULL,
	`revision` integer DEFAULT 1 NOT NULL,
	`created_at` text NOT NULL,
	`updated_at` text NOT NULL,
	`stored_at` text NOT NULL,
	PRIMARY KEY(`owner_key`, `site_id`)
);
--> statement-breakpoint
CREATE INDEX `saved_sites_owner_updated_idx` ON `saved_sites` (`owner_key`,`updated_at`);