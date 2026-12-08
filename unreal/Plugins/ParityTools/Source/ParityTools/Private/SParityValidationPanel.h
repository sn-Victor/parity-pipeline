// The Shot Validation panel: a shot's validation issues or the level check's
// differences, by severity, rule, prim and message.
#pragma once

#include "CoreMinimal.h"
#include "ParityValidation.h"
#include "Widgets/DeclarativeSyntaxSupport.h"
#include "Widgets/SCompoundWidget.h"
#include "Widgets/Views/SListView.h"

class SEditableTextBox;

class SParityValidationPanel : public SCompoundWidget
{
public:
	SLATE_BEGIN_ARGS(SParityValidationPanel) {}
		SLATE_ARGUMENT(FString, UsdPath)
	SLATE_END_ARGS()

	void Construct(const FArguments& InArgs);

	/** Shows a report (what Validate and Check Level run, or one made elsewhere). */
	void ShowReport(const FParityReport& Report, const FText& Source);
	void SetUsdPath(const FString& Path);
	void RunValidate();
	void RunLevelCheck();

private:
	TSharedRef<ITableRow> GenerateRow(TSharedPtr<FParityIssue> Issue, const TSharedRef<STableViewBase>& Owner);
	void OnRowDoubleClicked(TSharedPtr<FParityIssue> Issue);
	FReply OnBrowse();
	FText CountText(const TCHAR* Severity) const;

	FString UsdPath;
	FParityReport Report;
	FText SourceText;
	TArray<TSharedPtr<FParityIssue>> Rows;
	TSharedPtr<SListView<TSharedPtr<FParityIssue>>> List;
	TSharedPtr<SEditableTextBox> PathBox;
};
