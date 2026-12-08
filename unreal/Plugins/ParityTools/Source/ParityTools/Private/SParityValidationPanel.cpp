#include "SParityValidationPanel.h"

#include "DesktopPlatformModule.h"
#include "Framework/Application/SlateApplication.h"
#include "IDesktopPlatform.h"
#include "Styling/AppStyle.h"
#include "Widgets/Input/SButton.h"
#include "Widgets/Input/SEditableTextBox.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/Layout/SBox.h"
#include "Widgets/Layout/SSeparator.h"
#include "Widgets/SBoxPanel.h"
#include "Widgets/Text/STextBlock.h"
#include "Widgets/Views/SHeaderRow.h"
#include "Widgets/Views/STableRow.h"

#define LOCTEXT_NAMESPACE "ParityValidationPanel"

namespace
{
	const FName ColSeverity("Severity");
	const FName ColRule("Rule");
	const FName ColPath("Prim");
	const FName ColMessage("Message");

	FSlateColor SeverityColor(const FString& Severity)
	{
		if (Severity == TEXT("error"))
		{
			return FSlateColor(FLinearColor(0.92f, 0.26f, 0.21f));
		}
		if (Severity == TEXT("warning"))
		{
			return FSlateColor(FLinearColor(0.98f, 0.71f, 0.16f));
		}
		return FSlateColor(FLinearColor(0.55f, 0.6f, 0.68f));
	}

	class SParityIssueRow : public SMultiColumnTableRow<TSharedPtr<FParityIssue>>
	{
	public:
		SLATE_BEGIN_ARGS(SParityIssueRow) {}
		SLATE_END_ARGS()

		void Construct(const FArguments&, const TSharedRef<STableViewBase>& Owner, TSharedPtr<FParityIssue> InIssue)
		{
			Issue = InIssue;
			SMultiColumnTableRow::Construct(FSuperRowType::FArguments().Padding(FMargin(0, 3)), Owner);
		}

		virtual TSharedRef<SWidget> GenerateWidgetForColumn(const FName& Column) override
		{
			FText Text;
			FSlateColor Color = FSlateColor::UseForeground();
			if (Column == ColSeverity)
			{
				Text = FText::FromString(Issue->Severity + (Issue->bFixable ? TEXT(" (fix)") : TEXT("")));
				Color = SeverityColor(Issue->Severity);
			}
			else if (Column == ColRule)
			{
				Text = FText::FromString(Issue->Rule);
			}
			else if (Column == ColPath)
			{
				Text = FText::FromString(Issue->Path);
			}
			else
			{
				Text = FText::FromString(Issue->Message);
			}
			return SNew(SBox).Padding(FMargin(6, 0)).VAlign(VAlign_Center)
				[
					SNew(STextBlock).Text(Text).ColorAndOpacity(Color).ToolTipText(FText::FromString(Issue->Message))
					.AutoWrapText(Column == ColMessage)
				];
		}

	private:
		TSharedPtr<FParityIssue> Issue;
	};
}

void SParityValidationPanel::Construct(const FArguments& InArgs)
{
	UsdPath = InArgs._UsdPath;
	SourceText = LOCTEXT("NoReport", "Pick a shot and press Validate");
	ChildSlot
	[
		SNew(SBorder).BorderImage(FAppStyle::GetBrush("ToolPanel.GroupBorder")).Padding(8)
		[
			SNew(SVerticalBox)
			+ SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 6)
			[
				SNew(SHorizontalBox)
				+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
				[
					SAssignNew(PathBox, SEditableTextBox)
					.Text(FText::FromString(UsdPath))
					.HintText(LOCTEXT("PathHint", "Shot USD file (sh010.usda)"))
					.OnTextCommitted_Lambda([this](const FText& T, ETextCommit::Type) { UsdPath = T.ToString(); })
				]
				+ SHorizontalBox::Slot().AutoWidth().Padding(4, 0)
				[
					SNew(SButton).Text(LOCTEXT("Browse", "Browse...")).OnClicked(this, &SParityValidationPanel::OnBrowse)
				]
				+ SHorizontalBox::Slot().AutoWidth().Padding(4, 0)
				[
					SNew(SButton).Text(LOCTEXT("Validate", "Validate"))
					.ToolTipText(LOCTEXT("ValidateTip", "Run the Parity validator on the shot"))
					.OnClicked_Lambda([this]() { RunValidate(); return FReply::Handled(); })
				]
				+ SHorizontalBox::Slot().AutoWidth().Padding(4, 0)
				[
					SNew(SButton).Text(LOCTEXT("LevelCheck", "Check Level"))
					.ToolTipText(LOCTEXT("LevelCheckTip", "Compare the current level with what the shot says Unreal should get"))
					.OnClicked_Lambda([this]() { RunLevelCheck(); return FReply::Handled(); })
				]
			]
			+ SVerticalBox::Slot().AutoHeight().Padding(0, 2, 0, 6)
			[
				SNew(SHorizontalBox)
				+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
				[
					SNew(STextBlock)
					.Font(FAppStyle::GetFontStyle("NormalFontBold"))
					.Text_Lambda([this]()
					{
						if (!Report.Error.IsEmpty())
						{
							return FText::FromString(Report.Error.Left(300));
						}
						return Report.Summary.IsEmpty() ? SourceText : FText::Format(
							LOCTEXT("SummaryFmt", "{0}: {1}"), SourceText, FText::FromString(Report.Summary));
					})
				]
				+ SHorizontalBox::Slot().AutoWidth().Padding(12, 0, 0, 0).VAlign(VAlign_Center)
				[
					SNew(STextBlock).ColorAndOpacity(SeverityColor(TEXT("error")))
					.Text_Lambda([this]() { return CountText(TEXT("error")); })
				]
				+ SHorizontalBox::Slot().AutoWidth().Padding(12, 0, 0, 0).VAlign(VAlign_Center)
				[
					SNew(STextBlock).ColorAndOpacity(SeverityColor(TEXT("warning")))
					.Text_Lambda([this]() { return CountText(TEXT("warning")); })
				]
			]
			+ SVerticalBox::Slot().FillHeight(1.0f)
			[
				SAssignNew(List, SListView<TSharedPtr<FParityIssue>>)
				.ListItemsSource(&Rows)
				.OnGenerateRow(this, &SParityValidationPanel::GenerateRow)
				.OnMouseButtonDoubleClick(this, &SParityValidationPanel::OnRowDoubleClicked)
				.SelectionMode(ESelectionMode::Single)
				.HeaderRow
				(
					SNew(SHeaderRow)
					+ SHeaderRow::Column(ColSeverity).DefaultLabel(LOCTEXT("Severity", "Severity")).FixedWidth(110)
					+ SHeaderRow::Column(ColRule).DefaultLabel(LOCTEXT("Rule", "Rule")).FixedWidth(70)
					+ SHeaderRow::Column(ColPath).DefaultLabel(LOCTEXT("Prim", "Prim")).FillWidth(0.35f)
					+ SHeaderRow::Column(ColMessage).DefaultLabel(LOCTEXT("Message", "Message")).FillWidth(0.65f)
				)
			]
			+ SVerticalBox::Slot().AutoHeight().Padding(0, 6, 0, 0)
			[
				SNew(STextBlock).ColorAndOpacity(FSlateColor::UseSubduedForeground())
				.Text(LOCTEXT("Hint", "Double-click a row to select the actor the prim became."))
			]
		]
	];
}

FText SParityValidationPanel::CountText(const TCHAR* Severity) const
{
	const int32 N = Report.Count(Severity);
	return FText::Format(LOCTEXT("CountFmt", "{0} {1}{2}"), FText::AsNumber(N), FText::FromString(Severity),
	                     FText::FromString(N == 1 ? TEXT("") : TEXT("s")));
}

void SParityValidationPanel::ShowReport(const FParityReport& InReport, const FText& Source)
{
	Report = InReport;
	SourceText = Source;
	Rows = Report.Issues;
	if (List.IsValid())
	{
		List->RequestListRefresh();
	}
}

void SParityValidationPanel::SetUsdPath(const FString& Path)
{
	UsdPath = Path;
	if (PathBox.IsValid())
	{
		PathBox->SetText(FText::FromString(Path));
	}
}

void SParityValidationPanel::RunValidate()
{
	ShowReport(ParityValidation::Validate(UsdPath), FText::FromString(FPaths::GetCleanFilename(UsdPath)));
}

void SParityValidationPanel::RunLevelCheck()
{
	ShowReport(ParityValidation::LevelCheck(UsdPath),
	           FText::Format(LOCTEXT("LevelFmt", "Level vs {0}"), FText::FromString(FPaths::GetCleanFilename(UsdPath))));
}

TSharedRef<ITableRow> SParityValidationPanel::GenerateRow(TSharedPtr<FParityIssue> Issue,
                                                          const TSharedRef<STableViewBase>& Owner)
{
	return SNew(SParityIssueRow, Owner, Issue);
}

void SParityValidationPanel::OnRowDoubleClicked(TSharedPtr<FParityIssue> Issue)
{
	if (Issue.IsValid())
	{
		ParityValidation::SelectActorForPrim(Issue->Path);
	}
}

FReply SParityValidationPanel::OnBrowse()
{
	IDesktopPlatform* Desktop = FDesktopPlatformModule::Get();
	TArray<FString> Files;
	if (Desktop && Desktop->OpenFileDialog(FSlateApplication::Get().FindBestParentWindowHandleForDialogs(nullptr),
	                                       TEXT("Parity shot"), FPaths::GetPath(UsdPath), TEXT(""),
	                                       TEXT("USD (*.usd;*.usda;*.usdc)|*.usd;*.usda;*.usdc"), EFileDialogFlags::None,
	                                       Files) && Files.Num() > 0)
	{
		SetUsdPath(FPaths::ConvertRelativePathToFull(Files[0]));
		RunValidate();
	}
	return FReply::Handled();
}

#undef LOCTEXT_NAMESPACE
