CREATE TABLE `saved_site_operations` (
	`owner_key` text NOT NULL,
	`site_id` text NOT NULL,
	`operation_id` text NOT NULL,
	`operation` text NOT NULL,
	`expected_revision` integer NOT NULL,
	`created_at` text NOT NULL,
	`expires_at` text,
	PRIMARY KEY(`owner_key`, `site_id`),
	CONSTRAINT "saved_site_operations_operation_check" CHECK("saved_site_operations"."operation" IN ('delete', 'canonical-sync'))
);
--> statement-breakpoint
CREATE TABLE `saved_site_tombstones` (
	`owner_key` text NOT NULL,
	`site_id` text NOT NULL,
	`deleted_at` text NOT NULL,
	PRIMARY KEY(`owner_key`, `site_id`)
);
