import React from "react";
import { PageHeader } from "../components/Primitives";
import TrainerPackagesShop, { LESSON_PACKAGE_DESCRIPTION } from "../components/TrainerPackagesShop";

// F-25-6 (2 Oct 2026): a buying surface reachable from the menu for every
// account that may buy a trainer's lesson package: owners and parents for the
// riders they may act for, barn management for any rider in the barn.
export default function LessonPackages() {
  return (
    <div data-testid="lesson-packages-page">
      <PageHeader eyebrow="Lessons" title="Lesson packages" subtitle={LESSON_PACKAGE_DESCRIPTION} />
      <TrainerPackagesShop showDescription={false} />
    </div>
  );
}
